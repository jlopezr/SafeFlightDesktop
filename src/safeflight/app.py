# SafeFlight v0.2.0 RC - video RTP/RTSP
# The package init comes first (DroneKit shim), also when this file is run directly.
import safeflight  # noqa: F401
from safeflight import i18n
from safeflight.i18n import t

# isort: split
import argparse
import asyncio
import contextlib
import json
import math
import os
import sys
import threading
import time
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, TypedDict

import flet as ft
import flet.canvas as cv
import flet_charts as fch
import flet_map as fmap
from dronekit import VehicleMode
from PIL import Image

from safeflight.config.app_logging import active_log_path, start_session_log
from safeflight.config.app_paths import resource_dir, user_config_dir
from safeflight.config.connection_profiles import (
    ConnectionProfile,
    ProfileStore,
    redact_url,
)
from safeflight.config.map_view import MapFollower, MapViewStore, vehicle_position
from safeflight.config.single_session import SingleSession
from safeflight.link.drone_manager import DroneManager
from safeflight.mission import mission_plan as mplan
from safeflight.mission import sitl_result as sitl
from safeflight.mission.trajectory import Trajectory
from safeflight.safety import command_guard as cg
from safeflight.safety import sitl_trust as sitl_trust
from safeflight.ui.connection_profiles_panel import ConnectionProfilesPanel
from safeflight.ui.live_video import LiveVideo
from safeflight.ui.sticky_text import StickyLength
from safeflight.video import ar_projection as arp

_g_drone_manager: DroneManager | None = None


# Geometry of the video container inside the main Stack: it changes size, never parent.
class _ContainerBounds(TypedDict):
    left: int | None
    top: int | None
    right: int | None
    bottom: int | None
    width: int | None
    height: int | None


VIDEO_FULL: _ContainerBounds = {
    "left": 0,
    "top": 0,
    "right": 0,
    "bottom": 0,
    "width": None,
    "height": None,
}
VIDEO_MINI: _ContainerBounds = {
    "left": None,
    "top": None,
    "right": 16,
    "bottom": 70,
    "width": 320,
    "height": 190,
}


def patch_dronekit_modes():
    """Parche para Dronekit: inyecta modos y evita bloqueos."""
    standard_modes = {
        0: "STABILIZE",
        1: "ACRO",
        2: "ALT_HOLD",
        3: "AUTO",
        4: "GUIDED",
        5: "LOITER",
        6: "RTL",
        7: "CIRCLE",
        9: "LAND",
        11: "DRIFT",
        13: "SPORT",
        14: "FLIP",
        15: "AUTOTUNE",
        16: "POSHOLD",
        17: "BRAKE",
        18: "THROW",
        19: "AVOID_ADSB",
        20: "GUIDED_NOGPS",
        21: "SMART_RTL",
        22: "FLOWHOLD",
        23: "FOLLOW",
        24: "ZIGZAG",
        25: "SYSTEMID",
        26: "AUTOROTATE",
        27: "AUTO_RTL",
    }

    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--env-mode", choices=["dev", "prod"])
    args, _ = parser.parse_known_args()

    env_mode = (args.env_mode or os.getenv("ENV_MODE", "dev")).lower()
    os.environ["ENV_MODE"] = env_mode
    try:
        fixed_mode_map = getattr(VehicleMode, "fixed_mode_map", None)
        if fixed_mode_map is None:
            setattr(VehicleMode, "fixed_mode_map", standard_modes)  # noqa: B010 -- DroneKit adds it dynamically.
        else:
            fixed_mode_map.update(standard_modes)
    except Exception as e:
        print(f"Nota: No se pudo actualizar fixed_mode_map (no crítico): {e}")

    original_init = VehicleMode.__init__

    def safe_init(self, name):
        if isinstance(name, int):
            name = standard_modes.get(name, f"UNKNOWN_{name}")
        elif name is None:
            name = "UNKNOWN"
        original_init(self, name)

    VehicleMode.__init__ = safe_init
    print("Dronekit Patch: interceptor de modos activado.")


patch_dronekit_modes()


# Web mode serves one Page per browser tab, but the vehicle link and video are global:
# only one tab may own the UI (see models/SingleSession.py).
_ui_session = SingleSession()


@dataclass
class SimplePoint:
    x: float
    y: float
    z: float
    name: str | None = None


class SafeFlightApp:
    def __init__(self, page: ft.Page):
        self.page = page
        self.page.title = "SafeFlight"
        i18n.apply_to_page(self.page)
        self.page.theme_mode = ft.ThemeMode.DARK
        self.page.padding = 0
        self.page.spacing = 0
        self.page.window.width = 1366
        self.page.window.height = 768
        self.page.window.min_width = 1100
        self.page.window.min_height = 650
        self.page.bgcolor = "#111111"
        self.page.on_close = self._on_page_close
        self.page.on_disconnect = self._on_page_disconnect
        if not self.page.web:
            # The window is closed by _on_window_event, after the video player is disposed.
            self.page.window.prevent_close = True
            self.page.window.on_event = self._on_window_event

        self._shutdown_lock = threading.Lock()
        self._shutdown_done = False

        self.video_task = None
        self.ui_task = None
        self.session_id = f"{id(self)}"
        self.selected_control_mode = DroneManager.CONTROL_TRAJECTORY

        # ----------------------------------------------------
        # RECURSOS
        # ----------------------------------------------------
        self.base_dir = str(resource_dir())
        self.assets_dir = os.path.join(self.base_dir, "assets")
        self.icon_path = os.path.join(self.assets_dir, "drone_icon.png")

        # Perfiles de conexión (SIYI / 5G-VPN / SITL / personalizados).
        self.profile_store = ProfileStore().load()
        for warning in self.profile_store.warnings:
            print(f"[PROFILES] {warning}")
        self.active_profile = self.profile_store.active
        self.connected_profile_id = None
        print(
            f"[PROFILES] Perfil activo: {self.active_profile.name} | "
            f"MAVLink {self.active_profile.mavlink_connection_string()} | "
            f"Vídeo {self.active_profile.video_summary()} | "
            f"Archivo {self.profile_store.path}"
        )

        try:
            self.drone_img_raw = Image.open(self.icon_path).convert("RGBA")
        except Exception:
            self.drone_img_raw = Image.new("RGBA", (60, 60), color=(0, 255, 0, 160))

        # ----------------------------------------------------
        # ESTADO / MANAGERS
        # ----------------------------------------------------
        global _g_drone_manager
        if _g_drone_manager is None:
            _g_drone_manager = DroneManager()
        # This app instance always owns a manager while it is alive. On close we
        # release the shared global for the next instance but retain this reference
        # so shutdown callbacks cannot observe a transient ``None``.
        self.drone_manager: DroneManager = _g_drone_manager
        self.is_updating = False
        self.drone_marker = None
        self.drone_path_layer = None
        self.flight_start_time = None
        self.path_points: list[tuple[float, float]] = []
        self.last_heading = -1
        self.altitude_history: list[float] = []
        self.is_video_main = False
        # Map view: saved operator view or world view; vehicle GPS only when trustworthy.
        self.map_view_store = MapViewStore().load()
        if self.map_view_store.warning:
            print(f"[MAPA] {self.map_view_store.warning}", flush=True)
        _view = self.map_view_store.initial_view()
        self.map_follower = MapFollower(follow=True)
        self.map_current_view = (_view.lat, _view.lon, _view.zoom)
        self.drone_icon_container = None
        self._pressed_keys: set = set()

        self.vr_enabled = False
        self.ar_camera, _ar_warning = arp.load_camera()
        if _ar_warning:
            print(f"[AR] {_ar_warning}", flush=True)
        self.current_trajectory = Trajectory("test_trajectory")
        self.trajectory_path = None
        self.trajectory_markers = []
        self.selected_waypoint_index = None
        self.is_creating_trajectory = False
        self.altitude_mode = "constant"

        self.sidebar_visible = False
        self.telemetry_visible = False

        # estado diálogos / picker
        self.pending_file_action = None  # "save_trajectory" | "load_trajectory"

        self.takeoff_thread = None
        self.takeoff_stop_event = threading.Event()
        # Flight state shown by the TAKEOFF button (Flet 0.82 Button has no `text`).
        self._ui_flying = False

        self.connection_thread = None
        self.connection_stop_event = threading.Event()

        # vídeo: reproductor nativo (ui/LiveVideo.py); geometría virtual de la AR (16:9)
        self.ar_frame_size = (1280, 720)
        self.ar_canvas_size = (0.0, 0.0)

        # sincronización UI
        self.ui_lock = threading.Lock()
        self.closing = False

        self.pressed_keys = set()

        # ----------------------------------------------------
        # FILE PICKER
        # ----------------------------------------------------
        self.file_picker = ft.FilePicker()
        self.file_picker.on_result = self._on_file_picker_result
        self.page.services.append(self.file_picker)

        # ----------------------------------------------------
        # SNACK / DIALOGS
        # ----------------------------------------------------
        self.snack = ft.SnackBar(content=ft.Text(""), open=False)
        self.page.overlay.append(self.snack)

        # diálogo altura variable waypoint
        self.pending_wp_coords = None

        self.wp_alt_field = ft.TextField(
            label=t("Altura relativa (m)"),
            autofocus=True,
            keyboard_type=ft.KeyboardType.NUMBER,
            bgcolor="#1b1b1b",
            color="white",
        )

        self.wp_popup = ft.Container(
            visible=False,
            expand=True,
            bgcolor="#00000099",
            alignment=ft.Alignment(0, 0),
            content=ft.Container(
                width=360,
                padding=20,
                border_radius=12,
                bgcolor="#202020",
                border=ft.Border.all(1, "#444444"),
                content=ft.Column(
                    tight=True,
                    spacing=12,
                    controls=[
                        ft.Text("Waypoint", size=20, weight=ft.FontWeight.BOLD, color="white"),
                        ft.Text(t("Introduce la altura relativa del waypoint."), color="white"),
                        self.wp_alt_field,
                        ft.Row(
                            alignment=ft.MainAxisAlignment.END,
                            controls=[
                                ft.TextButton(t("Cancelar"), on_click=self._cancel_wp_alt_dialog),
                                ft.Button(t("Aceptar"), on_click=self._confirm_wp_alt_dialog),
                            ],
                        ),
                    ],
                ),
            ),
        )

        # ----------------------------------------------------
        # CONTROLES PRINCIPALES
        # ----------------------------------------------------
        self._build_sidebar()
        self._build_main_area()
        self._build_telemetry_area()
        self._build_root()

        # Inicialmente paneles ocultos
        self.sidebar.visible = False
        self.telemetry_frame.visible = False
        self._safe_page_update()
        self._start_background_services()

    def _kb_control_worker(self):
        """
        Inspirado en el updateuiloop de tkinter que llamaba dronemanager.tick()
        directamente en el hilo principal. Aquí usamos un hilo dedicado porque
        send_mavlink() es bloqueante y no puede correr en asyncio.
        """
        while self._kb_thread_running and not self.closing:
            try:
                if self.is_updating:
                    self.drone_manager.set_speed(self.speed_slider.value)
                    self.drone_manager.tick()
            except Exception as e:
                print(f"KB Worker error: {e}")
            time.sleep(0.04)  # 25Hz — ArduPilot GUIDED acepta 10-25Hz

    async def _auto_clear_key(self, key: str):
        await asyncio.sleep(0.15)
        self.pressed_keys.discard(key)
        self._push_keys_to_controller()

    async def _move_map_to(self, view):
        """Moves the map camera; failures (map not mounted yet) are retried on the next update."""
        try:
            await self.map_widget.center_on(
                point=fmap.MapLatitudeLongitude(view.lat, view.lon), zoom=view.zoom
            )
            self.map_current_view = (view.lat, view.lon, view.zoom)
            return True
        except Exception:
            return False

    def _preserve_map_view(self):
        """The map widget is rebuilt when panels move: reopen it on the current view."""
        lat, lon, zoom = self.map_current_view
        self.map_widget.initial_center = fmap.MapLatitudeLongitude(lat, lon)
        self.map_widget.initial_zoom = zoom

    def _on_map_position_change(self, e):
        try:
            self.map_current_view = (e.coordinates.latitude, e.coordinates.longitude, e.camera.zoom)
        except Exception:
            return
        if getattr(e, "has_gesture", False) and self.map_follower.user_moved_map():
            self.follow_drone_switch.value = False
            self._update_map_source_text(t("Seguimiento desactivado al mover el mapa"))
            self._safe_page_update()

    def _update_map_source_text(self, extra=None):
        if self.map_follower.last_position is not None:
            source = t("posición del dron (GPS 3D)")
        elif self.map_view_store.saved is not None:
            source = t("vista inicial guardada")
        else:
            source = t("vista mundial (sin GPS válido del dron)")
        self.map_source_text.value = t("Mapa: {source}", source=source) + (
            f" · {extra}" if extra else ""
        )

    async def _on_follow_drone_change(self, e):
        view = self.map_follower.set_follow(bool(self.follow_drone_switch.value))
        if self.follow_drone_switch.value and view is None:
            self._update_map_source_text(t("se centrará con el primer GPS 3D válido"))
        else:
            self._update_map_source_text()
        if view is not None:
            await self._move_map_to(view)
        self._safe_page_update()

    async def _save_map_view(self, e=None):
        try:
            camera = await self.map_widget.get_camera()
            view = self.map_view_store.save_view(
                camera.center.latitude, camera.center.longitude, camera.zoom
            )
        except Exception as exc:
            self._show_message(
                t("No se pudo guardar la vista del mapa: {exc}", exc=exc), error=True
            )
            return
        print(
            f"[MAPA] Vista inicial guardada: {view.lat:.6f}, {view.lon:.6f} · zoom {view.zoom:.1f}",
            flush=True,
        )
        self._update_map_source_text()
        self._show_message(t("Vista guardada como ubicación inicial del mapa."))

    def _clear_map_view(self, e=None):
        self.map_view_store.clear()
        self._update_map_source_text()
        self._show_message(
            t("Vista inicial eliminada: el mapa abrirá en la vista mundial sin GPS del dron.")
        )

    def _on_page_disconnect(self, e):
        self._on_closing("disconnect")

    def _on_page_close(self, e):
        self._on_closing("close")

    async def _on_window_event(self, e):
        if e.type != ft.WindowEventType.CLOSE:
            return
        # A client that exits with a live player can crash in libmpv (see
        # LiveVideo.release); the session cleanup runs when the window is gone.
        try:
            await self.live_video.release()
        finally:
            await self.page.window.destroy()

    def _set_hud(self, label, text):
        sticky = self._hud_lengths.get(id(label))
        if sticky is None:
            sticky = self._hud_lengths[id(label)] = StickyLength()
        label.value = sticky.fit(text)

    def _normalize_key(self, key: str) -> str:
        return (key or "").strip().lower()

    def _text_input_has_focus(self) -> bool:
        return getattr(self.conn_entry, "focused", False) or getattr(
            self.wp_alt_field, "focused", False
        )

    def _push_keys_to_controller(self):
        kb = getattr(self.drone_manager, "kb_controller", None)
        if kb:
            kb.set_pressed_keys(self._pressed_keys)

    def _clear_keyboard_state(self):
        self._pressed_keys.clear()
        kb = getattr(self.drone_manager, "kb_controller", None)
        if kb:
            kb.set_pressed_keys(set())

    def _map_event_fallback(self, e):
        try:
            print("MAP EVENT:", getattr(e, "event_type", None), getattr(e, "coordinates", None))

            event_type = getattr(e, "event_type", None)
            coords = getattr(e, "coordinates", None)

            if not self.is_creating_trajectory:
                return

            event_name = str(getattr(event_type, "value", event_type))
            if event_name not in ("tap", "MapEventType.TAP"):
                return

            if coords is None:
                return

            self._handle_new_map_point(coords.latitude, coords.longitude)
        except Exception as ex:
            print(f"[MAP EVENT FALLBACK] {ex}")

    # ========================================================
    # UI BUILDERS
    # ========================================================
    def _build_sidebar(self):
        self.profile_dropdown = ft.Dropdown(
            label=t("Perfil de conexión"),
            value=self.active_profile.id,
            dense=True,
            options=self._profile_options(),
            on_select=self._on_profile_selected,
        )
        self.conn_entry = ft.TextField(
            label="MAVLink",
            value=self.active_profile.mavlink_connection_string(),
            read_only=True,
            dense=True,
            border=ft.OutlineInputBorder(border_radius=10),
            bgcolor="#1b1b1b",
            color="white",
        )
        # Named for screen readers and GUI tests: on macOS Flutter exposes neither a
        # text field's label nor, reliably, its value (flutter#197101).
        self.conn_semantics = ft.Semantics(
            label="MAVLink", value=self.conn_entry.value, container=True, content=self.conn_entry
        )
        self.btn_edit_profiles = ft.TextButton(
            t("Editar perfiles…"),
            on_click=self._open_profiles_panel,
            disabled=bool(self.page.web),
        )
        self.link_status_text = ft.Text(t("MAVLink: sin conexión"), size=12, color="#aaaaaa")

        self.speed_value_text = ft.Text("1.0 m/s", color="#3b8ed0", size=13)
        self.alt_value_text = ft.Text("2 m", color="#3b8ed0", size=13)

        self.speed_slider = ft.Slider(
            min=0.1,
            max=5.0,
            value=0.5,
            divisions=49,
            on_change=self._on_speed_slider_change,
            autofocus=False,
        )

        self.alt_slider = ft.Slider(
            min=1,
            max=20,
            value=2.5,
            divisions=19,
            on_change=self._on_alt_slider_change,
            autofocus=False,
        )

        self.connect_label = ft.Text(t("CONECTAR"))
        self.btn_connect = ft.Button(
            content=self.connect_label,
            bgcolor="#28a745",
            color="white",
            on_click=self._connect_action,
            style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=10)),
        )

        # Keyboard control sends velocity setpoints: only selectable during an
        # authorised control session (CommandGuard also blocks it at the link).
        self.radio_keyboard = ft.Radio(
            value=DroneManager.CONTROL_KEYBOARD, label=t("Teclado"), disabled=True
        )
        self.controlmode_radio = ft.RadioGroup(
            value=DroneManager.CONTROL_TRAJECTORY,
            on_change=self.on_control_mode_change,
            content=ft.Column(
                spacing=2,
                controls=[
                    self.radio_keyboard,
                    ft.Radio(value=DroneManager.CONTROL_TRAJECTORY, label=t("Trayectoria")),
                ],
            ),
        )

        self.takeoff_label = ft.Text("TAKEOFF")
        self.btn_takeoff = ft.Button(
            content=self.takeoff_label,
            disabled=True,
            height=40,
            on_click=self._takeoff_action,
            style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=10)),
            bgcolor="#3b8ed0",
            color="white",
        )

        self.land_label = ft.Text("LAND")
        self.btn_land = ft.Button(
            content=self.land_label,
            disabled=True,
            bgcolor="#e67e22",
            color="white",
            on_click=self._land_action,
            style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=10)),
        )

        self.btn_rtl = ft.Button(
            "RTL",
            disabled=True,
            bgcolor="#8e44ad",
            color="white",
            on_click=self._rtl_action,
            style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=10)),
        )
        self.control_status_text = ft.Text(
            t("SOLO MONITORIZACIÓN · comandos bloqueados"),
            size=12,
            color="#f0b429",
            weight=ft.FontWeight.BOLD,
        )
        self.btn_authorize = ft.TextButton(
            t("Autorizar control…"), on_click=self._open_authorize_dialog, disabled=True
        )
        self.btn_revoke = ft.TextButton(t("Revocar"), on_click=self._revoke_session, disabled=True)

        self.traj_switch = ft.Switch(
            label=t("Crear trayectoria"),
            value=False,
            on_change=self._on_traj_switch_change,
        )
        self.radio_button_constant = ft.Radio(
            value="constant", label=t("Altura constante de despegue"), autofocus=False
        )
        self.radio_button_variable = ft.Radio(
            value="variable", label=t("Altura variable"), autofocus=False
        )
        self.alt_mode_radio = ft.RadioGroup(
            value="constant",
            on_change=self._on_altitude_mode_change,
            content=ft.Column(
                spacing=2,
                controls=[self.radio_button_constant, self.radio_button_variable],
            ),
        )

        self.btn_save_traj = ft.Button(
            t("Guardar trayectoria"),
            bgcolor="#3b8ed0",
            color="white",
            on_click=self._save_trajectory_to_file,
        )
        self.btn_load_traj = ft.Button(
            t("Importar trayectoria"),
            on_click=self._load_trajectory_from_file,
        )
        self.btn_clear_traj = ft.Button(
            t("Borrar trayectoria"),
            bgcolor="#e74c3c",
            color="white",
            on_click=self._clear_trajectory,
        )

        self.mission_plan = None
        self.btn_import_plan = ft.Button(
            t("Importar .plan"),
            icon=ft.Icons.MAP_OUTLINED,
            on_click=self._import_mission_plan,
        )
        self.btn_clear_plan = ft.TextButton(
            t("Quitar misión"),
            on_click=self._clear_mission_plan,
            disabled=True,
        )
        self.mission_status_text = ft.Text(
            t("Sin misión cargada"), color="#aaaaaa", size=12, weight=ft.FontWeight.BOLD
        )
        self.mission_summary_text = ft.Text("", color="#dddddd", size=11, visible=False)
        self.mission_issues_text = ft.Text(
            "", color="#cbd5e1", size=10, selectable=True, visible=False
        )
        self.mission_result = None
        self.btn_import_result = ft.TextButton(
            t("Importar resultado SITL"),
            icon=ft.Icons.FACT_CHECK_OUTLINED,
            on_click=self._import_sitl_result,
            disabled=True,
        )
        self.mission_result_title = ft.Text("", size=11, weight=ft.FontWeight.BOLD, visible=False)
        self.mission_result_text = ft.Text(
            "", color="#cbd5e1", size=10, selectable=True, visible=False
        )

        self.follow_drone_switch = ft.Switch(
            label=t("Seguir dron"),
            value=True,
            on_change=self._on_follow_drone_change,
        )
        self.btn_save_map_view = ft.TextButton(
            t("Guardar esta vista como ubicación inicial"),
            on_click=self._save_map_view,
        )
        self.btn_clear_map_view = ft.TextButton(
            t("Olvidar vista guardada"),
            on_click=self._clear_map_view,
        )
        self.map_source_text = ft.Text("", color="#aaaaaa", size=11)
        self._update_map_source_text()

        self.ar_info_text = ft.Text(self._ar_info(), color="#aaaaaa", size=10)
        self.vr_switch = ft.Switch(
            label=t("Realidad aumentada (AR)"),
            value=False,
            on_change=self._on_vr_switch_change,
        )

        self.video_port_info_text = ft.Text(
            t("Fuente en uso: {video_summary}", video_summary=self.active_profile.video_summary()),
            color="#aaaaaa",
            size=11,
        )
        self.video_state_text = ft.Text(
            t("● Conectando"), color="#facc15", size=13, weight=ft.FontWeight.BOLD
        )
        self.video_summary_text = ft.Text("—", color="#dddddd", size=12)
        self.video_reason_text = ft.Text("", color="#fb923c", size=11, visible=False)
        self.video_diag_text = ft.Text("", color="#9ca3af", size=10, selectable=True, visible=False)
        self.btn_video_diag = ft.TextButton(
            t("Diagnóstico"), on_click=self._toggle_video_diagnostics
        )
        self.video_panel = ft.Column(
            spacing=3,
            controls=[
                self.video_state_text,
                self.video_summary_text,
                self.video_reason_text,
                self.video_port_info_text,
                ft.Text(t("Se cambia en el perfil (Editar perfiles…)."), color="#777777", size=10),
                self.btn_video_diag,
                self.video_diag_text,
            ],
        )
        log_path = active_log_path()
        self.log_path_text = ft.Text(
            f"Log: {log_path}" if log_path else t("Log: solo consola"),
            color="#777777",
            size=10,
            selectable=True,
        )

        self.sidebar = ft.Container(
            width=260,
            bgcolor="#181818",
            padding=20,
            content=ft.Column(
                scroll=ft.ScrollMode.AUTO,
                spacing=10,
                controls=[
                    ft.Text("SAFEFLIGHT", size=22, weight=ft.FontWeight.BOLD),
                    self.profile_dropdown,
                    self.conn_semantics,
                    self.btn_edit_profiles,
                    self.btn_connect,
                    self.link_status_text,
                    ft.Divider(color="#333333"),
                    ft.Text(
                        t("AJUSTES DE MISIÓN"),
                        size=12,
                        weight=ft.FontWeight.BOLD,
                        color="gray",
                    ),
                    ft.Text(t("Velocidad:"), size=13),
                    self.speed_slider,
                    self.speed_value_text,
                    ft.Text(t("Altura de despegue (m):"), size=13),
                    self.alt_slider,
                    self.alt_value_text,
                    ft.Divider(color="#333333"),
                    ft.Text(
                        t("MANDOS"),
                        size=12,
                        weight=ft.FontWeight.BOLD,
                        color="gray",
                    ),
                    self.control_status_text,
                    ft.Row([self.btn_authorize, self.btn_revoke], spacing=4, wrap=True),
                    self.controlmode_radio,
                    self.btn_takeoff,
                    ft.Row([self.btn_land, self.btn_rtl], spacing=8),
                    ft.Divider(color="#333333"),
                    ft.Text(
                        t("ÓRDENES DE TRAYECTORIA"),
                        size=12,
                        weight=ft.FontWeight.BOLD,
                        color="gray",
                    ),
                    self.traj_switch,
                    ft.Text(t("Altura de la trayectoria:"), size=13),
                    self.alt_mode_radio,
                    self.btn_save_traj,
                    self.btn_load_traj,
                    self.btn_clear_traj,
                    ft.Divider(color="#333333"),
                    ft.Text(
                        t("MISIÓN (.plan)"),
                        size=12,
                        weight=ft.FontWeight.BOLD,
                        color="gray",
                    ),
                    ft.Text(
                        t("Solo visualización y validación: no se envía nada al vehículo."),
                        color="#777777",
                        size=10,
                    ),
                    ft.Row([self.btn_import_plan, self.btn_clear_plan], spacing=4, wrap=True),
                    self.mission_status_text,
                    self.mission_summary_text,
                    self.mission_issues_text,
                    self.btn_import_result,
                    self.mission_result_title,
                    self.mission_result_text,
                    ft.Divider(color="#333333"),
                    ft.Text(
                        t("MAPA"),
                        size=12,
                        weight=ft.FontWeight.BOLD,
                        color="gray",
                    ),
                    self.follow_drone_switch,
                    self.map_source_text,
                    self.btn_save_map_view,
                    self.btn_clear_map_view,
                    ft.Divider(color="#333333"),
                    ft.Text(
                        t("AJUSTES DE LA APLICACIÓN"),
                        size=12,
                        weight=ft.FontWeight.BOLD,
                        color="gray",
                    ),
                    self.vr_switch,
                    self.ar_info_text,
                    ft.Divider(color="#333333"),
                    ft.Text(
                        t("VÍDEO"),
                        size=12,
                        weight=ft.FontWeight.BOLD,
                        color="gray",
                    ),
                    self.video_panel,
                    self.log_path_text,
                ],
            ),
        )

    def on_control_mode_change(self, e):
        value = e.control.value
        ok = self.drone_manager.select_control_mode(value)
        if ok:
            self.selected_control_mode = value
        else:
            self.controlmode_radio.value = self.selected_control_mode
        self._safe_page_update()

    def _build_main_area(self):
        # VIDEO: reproductor nativo + capa AR (Canvas) + indicador de estado.
        # El contenedor del vídeo nunca cambia de padre ni de posición (ui/LiveVideo.py).
        self.ar_canvas = cv.Canvas(
            shapes=[], on_resize=self._on_ar_canvas_resize, resize_interval=100
        )

        # Indicador independiente del fotograma: mantiene su tamaño en
        # la vista previa pequeña y en la vista principal.
        self.video_status_text = ft.Text(
            t("● CONECTANDO"),
            color="#facc15",
            size=11,
            weight=ft.FontWeight.BOLD,
            no_wrap=True,
        )
        self.video_metrics_text = ft.Text(
            "RTSP",
            color="#cbd5e1",
            size=10,
            no_wrap=True,
        )
        self.video_status_overlay = ft.Container(
            top=8,
            left=8,
            padding=ft.Padding.symmetric(horizontal=10, vertical=7),
            bgcolor="#111827",
            border_radius=8,
            content=ft.Column(
                tight=True,
                spacing=2,
                controls=[
                    self.video_status_text,
                    self.video_metrics_text,
                ],
            ),
        )
        self._video_status_last_update = 0.0
        self._video_state_logged = None

        self.live_video = LiveVideo(
            updater=lambda control: self._safe_control_update(control, "video.update"),
            overlays=[self.ar_canvas, self.video_status_overlay],
            web=bool(self.page.web),
        )
        self.video_container_big = ft.Container(
            bgcolor="black",
            border_radius=12,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            content=self.live_video.control,
            **VIDEO_FULL,
        )

        # MAPA LEAFLET
        self.tile_layer = fmap.TileLayer(
            # url_template="https://mt0.google.com/vt/lyrs=s&hl=en&x={x}&y={y}&z={z}",
            url_template="https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
            # url_template="https://tile.openstreetmap.org/{z}/{x}/{y}.png",
            user_agent_package_name="safeflight_app",
            # By default a tile that failed once stays blank until restart; this retries it
            # once it has left the screen (panning or zooming away and back).
            evict_error_tile_strategy=fmap.TileLayerEvictErrorTileStrategy.NOT_VISIBLE_RESPECT_MARGIN,
            on_image_error=lambda e: print(f"[MAP] Tile no cargado: {e.data}"),
        )
        self.drone_marker_layer = fmap.MarkerLayer(markers=[])

        self.drone_marker = None

        self.trajectory_marker_layer = fmap.MarkerLayer(markers=[])
        self.drone_path_layer = fmap.PolylineLayer(polylines=[])
        self.trajectory_path_layer = fmap.PolylineLayer(polylines=[])
        # Imported .plan mission: display only, kept apart from the editable trajectory.
        self.mission_path_layer = fmap.PolylineLayer(polylines=[])
        self.mission_marker_layer = fmap.MarkerLayer(markers=[])

        self.map_layers = [
            self.tile_layer,
            self.mission_path_layer,
            self.drone_path_layer,
            self.trajectory_path_layer,
            self.mission_marker_layer,
            self.drone_marker_layer,
            self.trajectory_marker_layer,
        ]

        self.map_widget = fmap.Map(
            expand=True,
            initial_center=fmap.MapLatitudeLongitude(
                self.map_current_view[0], self.map_current_view[1]
            ),
            initial_zoom=self.map_current_view[2],
            interaction_configuration=fmap.InteractionConfiguration(
                flags=fmap.InteractionFlag.ALL,
                keyboard_configuration=fmap.KeyboardConfiguration(
                    autofocus=False, enable_arrow_keys_panning=False, enable_wasd_panning=False
                ),
            ),
            on_tap=self._map_left_click_add_point,
            on_position_change=self._on_map_position_change,
            # on_event=self._map_event_fallback,
            layers=self.map_layers,
        )

        self.map_container_big = ft.Container(
            bgcolor="black",
            border_radius=12,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            content=self.map_widget,
            expand=True,
        )

        self.big_stack_content = ft.Stack(expand=True, controls=[])

        self.main_content_container = ft.Container(
            expand=True,
            content=self.big_stack_content,
        )

        self._mini_preview_placeholder = ft.Container()
        self.mini_preview_container = ft.Container(
            width=320,
            height=190,
            right=16,
            bottom=70,
            border_radius=12,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            border=ft.Border.all(),
        )

        self.btn_swap = ft.IconButton(
            tooltip=t("Intercambiar mapa y vídeo"),
            icon=ft.Icon(ft.Icons.REPEAT_ROUNDED, semantics_label=t("Intercambiar mapa y vídeo")),
            width=50,
            height=50,
            style=ft.ButtonStyle(
                bgcolor="#2b2b2b",
                color="white",
                shape=ft.RoundedRectangleBorder(radius=10),
            ),
            on_click=self._toggle_view,
        )

        self.btn_toggle_sidebar = ft.IconButton(
            tooltip=t("Mostrar u ocultar controles"),
            # macOS does not expose a tooltip as the accessible name; the icon's
            # label merges into the button's own node, which carries the action.
            icon=ft.Icon(ft.Icons.MENU_ROUNDED, semantics_label=t("Mostrar u ocultar controles")),
            width=50,
            height=50,
            style=ft.ButtonStyle(
                bgcolor="#1e1e2e",
                color="white",
                shape=ft.RoundedRectangleBorder(radius=10),
            ),
            on_click=self._toggle_sidebar,
        )

        self.btn_toggle_telemetry = ft.IconButton(
            tooltip=t("Mostrar u ocultar telemetría"),
            icon=ft.Icon(
                ft.Icons.BAR_CHART_ROUNDED, semantics_label=t("Mostrar u ocultar telemetría")
            ),
            width=50,
            height=50,
            style=ft.ButtonStyle(
                bgcolor="#1e1e2e",
                color="white",
                shape=ft.RoundedRectangleBorder(radius=10),
            ),
            on_click=self._toggle_telemetry,
        )

        self.lbl_arm = ft.Text("⬤", color="#e74c3c", size=12, weight=ft.FontWeight.BOLD)

        def hud_text(value):
            return ft.Text(value, no_wrap=True, color="#aaaaaa", size=12, weight=ft.FontWeight.BOLD)

        self.lbl_mode = hud_text(t("MODO: ---"))
        self.lbl_alt_hud = hud_text("A: 0.0m")
        self.lbl_dist_hud = hud_text("D: 0m")
        self.lbl_speed = hud_text("H: 0.0m/s")  # horizontal speed
        self.lbl_vspeed = hud_text("V: +0.0m/s")  # climb rate
        self.lbl_batt = hud_text("BAT: ---%")
        self.lbl_time = hud_text("T: 00:00")
        self.lbl_sats = hud_text("SAT: 0")
        # Each field keeps its recent longest width, so the bar does not jump on every update.
        self._hud_lengths = {}

        def sep():
            return ft.Text("|", color="#444444", size=12)

        self.hud_bar = ft.Column(
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            controls=[
                ft.Container(
                    bgcolor="#1e1e2e",
                    border_radius=12,
                    padding=ft.Padding.symmetric(horizontal=12, vertical=8),
                    # As wide as its texts (they grow once connected), centred by its slot.
                    content=ft.Row(
                        spacing=8,
                        tight=True,
                        alignment=ft.MainAxisAlignment.CENTER,
                        controls=[
                            self.lbl_arm,
                            sep(),
                            self.lbl_mode,
                            sep(),
                            self.lbl_alt_hud,
                            sep(),
                            self.lbl_dist_hud,
                            sep(),
                            self.lbl_speed,
                            sep(),
                            self.lbl_vspeed,
                            # sep(),
                            # self.lbl_batt,
                            sep(),
                            self.lbl_time,
                            sep(),
                            self.lbl_sats,
                        ],
                    ),
                )
            ],
        )

        self.main_view = ft.Container(
            expand=True,
            margin=10,
            border_radius=15,
            bgcolor="#1a1a1a",
            clip_behavior=ft.ClipBehavior.NONE,
            content=ft.Stack(
                expand=True,
                controls=[
                    self.main_content_container,
                    self.video_container_big,  # fixed index: see _arrange_views
                    self.mini_preview_container,
                    ft.Container(top=12, right=12, content=self.btn_swap),
                    ft.Container(bottom=10, left=10, content=self.btn_toggle_sidebar),
                    # Between the sidebar and telemetry buttons (10 + 50 px each, plus a gap).
                    ft.Container(
                        bottom=20,
                        left=70,
                        right=70,
                        alignment=ft.Alignment(0, 1),
                        content=self.hud_bar,
                    ),
                    ft.Container(bottom=10, right=10, content=self.btn_toggle_telemetry),
                    self.wp_popup,
                ],
            ),
        )

        self._arrange_views()

    def _build_telemetry_area(self):
        self.lbl_status = ft.Text(
            t("DESARMADO"),
            color="#e74c3c",
            size=16,
            weight=ft.FontWeight.BOLD,
        )

        self.alt_chart = fch.LineChart(
            data_series=[
                fch.LineChartData(
                    data=[fch.LineChartDataPoint(0, 0)],
                    stroke_width=2,
                    color="#3498db",
                    curved=False,
                )
            ],
            border=ft.Border.all(1, "#2f2f2f"),
            horizontal_grid_lines=fch.ChartGridLines(color="#2a2a2a", width=1),
            vertical_grid_lines=fch.ChartGridLines(color="#2a2a2a", width=1),
            left_axis=fch.ChartAxis(label_size=40),
            bottom_axis=fch.ChartAxis(label_size=30),
            bgcolor="#1e1e1e",
            expand=True,
            min_y=-1,
            max_y=10,
            min_x=0,
            max_x=10,
        )

        self.telemetry_frame = ft.Container(
            width=320,
            margin=10,
            padding=15,
            bgcolor="#181818",
            border_radius=0,
            content=ft.Column(
                expand=True,
                controls=[
                    self.lbl_status,
                    ft.Container(height=10),
                    self.alt_chart,
                ],
            ),
        )

    def _build_root(self):
        self._kb_listener = ft.KeyboardListener(
            autofocus=True,
            content=ft.Container(width=0, height=0),  # ← invisible, sin bloquear
            on_key_down=self._on_key_down,
            on_key_up=self._on_key_up,
        )
        self.page.overlay.append(self._kb_listener)  # ← overlay, NO el Stack

        self.root_content = ft.Row(
            expand=True,
            spacing=0,
            controls=[
                self.sidebar,
                self.main_view,
                self.telemetry_frame,
            ],
        )

        self.profiles_panel = ConnectionProfilesPanel(
            store=self.profile_store,
            on_saved=self._on_profile_saved,
            on_message=lambda msg, err: self._show_message(msg, error=err),
            on_update=self._update_profiles_panel,
        )

        self.root = ft.Stack(
            expand=True,
            controls=[
                self.root_content,  # ← solo esto, sin el kb_listener aquí
                self.profiles_panel.container,
                self._build_authorize_dialog(),
            ],
        )

        self.page.add(self.root)

    def _start_background_services(self):
        if self.closing:
            return

        self.closing = False
        self._shutdown_done = False
        self._kb_thread_running = True

        # The player is created once its container is mounted in its final place.
        self._apply_video_source(self.active_profile)

        self._kb_thread = threading.Thread(
            target=self._kb_control_worker,
            name=f"kb-worker-{self.session_id}",
            daemon=True,
        )
        self._kb_thread.start()

        self.video_task = self._safe_run_task(self._video_loop)
        self.ui_task = self._safe_run_task(self._update_ui_loop)

        print(f"Servicios en background iniciados [{self.session_id}]")

    # ========================================================
    # TOGGLES / LAYOUT
    # ========================================================
    def _toggle_sidebar(self, e=None):
        if self.closing:
            return
        self.sidebar_visible = not self.sidebar_visible
        self.sidebar.visible = self.sidebar_visible
        self._preserve_map_view()
        self.btn_toggle_sidebar.style = ft.ButtonStyle(
            bgcolor="#3b8ed0" if self.sidebar_visible else "#1e1e2e",
            color="white",
            shape=ft.RoundedRectangleBorder(radius=10),
        )
        self._safe_page_update()

    def _toggle_telemetry(self, e=None):
        if self.closing:
            return
        self.telemetry_visible = not self.telemetry_visible
        self.telemetry_frame.visible = self.telemetry_visible
        self._preserve_map_view()
        self.btn_toggle_telemetry.style = ft.ButtonStyle(
            bgcolor="#3b8ed0" if self.telemetry_visible else "#1e1e2e",
            color="white",
            shape=ft.RoundedRectangleBorder(radius=10),
        )
        self._safe_page_update()

    def _arrange_views(self):
        """Swap map and video. The video container only changes geometry (moving or
        reordering it would restart or crash the native player); the map moves between
        the full-size slot under the video and the preview slot above it."""
        self.big_stack_content.controls.clear()

        if self.is_video_main:
            print("VISTA PRINCIPAL: VIDEO | MAPA EN PREVIEW")
            for key, value in VIDEO_FULL.items():
                setattr(self.video_container_big, key, value)
            self.map_container_big.expand = False
            self.map_container_big.width = 320
            self.map_container_big.height = 190
            self.mini_preview_container.content = self.map_container_big
            self.mini_preview_container.visible = True
        else:
            print("VISTA PRINCIPAL: MAPA | VIDEO EN PREVIEW")
            # Never None: Flet 0.82 recorded a self-referencing previous content when a
            # container went None -> control, and the next diff recursed forever (fixed
            # in 1.x; the placeholder is kept, it costs nothing).
            self.mini_preview_container.content = self._mini_preview_placeholder
            self.mini_preview_container.visible = False
            self.map_container_big.expand = True
            self.map_container_big.width = None
            self.map_container_big.height = None
            self.big_stack_content.controls.append(self.map_container_big)
            for key, value in VIDEO_MINI.items():
                setattr(self.video_container_big, key, value)

        self._safe_page_update()

    def _toggle_view(self, e=None):
        if self.closing:
            return
        self.is_video_main = not self.is_video_main
        self._preserve_map_view()
        self._arrange_views()

    # ========================================================
    # EVENTOS CONTROLES
    # ========================================================
    def _on_key_down(self, e: ft.KeyDownEvent):
        if self._text_input_has_focus():
            return
        key = (e.key or "").strip().lower()
        self._pressed_keys.add(key)
        self._push_keys_to_controller()

    def _on_key_up(self, e: ft.KeyUpEvent):
        key = (e.key or "").strip().lower()
        self._pressed_keys.discard(key)
        self._push_keys_to_controller()

    def _on_speed_slider_change(self, e):
        if self.closing:
            return
        self.speed_value_text.value = f"{e.control.value:.1f} m/s"
        self._safe_page_update()

    def _on_alt_slider_change(self, e):
        if self.closing:
            return
        self.alt_value_text.value = f"{int(e.control.value)} m"
        self._safe_page_update()

    def _on_traj_switch_change(self, e):
        self.is_creating_trajectory = bool(e.control.value)
        print("TRAJ MODE:", self.is_creating_trajectory)

    def _on_altitude_mode_change(self, e):
        self.altitude_mode = e.control.value

    def _on_vr_switch_change(self, e):
        self.vr_enabled = bool(e.control.value)

    def _ar_info(self):
        cam = self.ar_camera
        text = t(
            "Mostrar Home y puntos de misión sobre el vídeo. {describe}.", describe=cam.describe()
        )
        if not cam.calibrated:
            text += t(" Posiciones APROXIMADAS (distancias con «~»).")
        elif not cam.stabilized:
            text += t(" Aproximadas también si falta la actitud del dron o hay alabeo > 5°.")
        return text

    def _ar_pose(self, vehicle):
        """(lat, lon, alt_rel, heading) only with a recent 3D fix; otherwise nothing is drawn."""
        loc = vehicle.location.global_relative_frame
        if loc is None or vehicle.heading is None:
            return None
        fix = vehicle.gps_0.fix_type if vehicle.gps_0 else None
        if vehicle_position(loc.lat, loc.lon, fix, self.drone_manager.gps_position_age_s()) is None:
            return None
        return loc.lat, loc.lon, loc.alt or 0.0, float(vehicle.heading)

    @staticmethod
    def _ar_attitude(vehicle):
        """(pitch_deg, roll_deg) of the vehicle, or None when not received."""
        att = getattr(vehicle, "attitude", None)
        if att is None or att.pitch is None or att.roll is None:
            return None
        return math.degrees(att.pitch), math.degrees(att.roll)

    def _ar_banner_shapes(self, has_pose, attitude, scale) -> list[cv.Shape]:
        """Top-right AR status label on the AR canvas."""
        reason = arp.accuracy(self.ar_camera, attitude)
        if not has_pose:
            label, color = t("AR: SIN POSICION GPS VALIDA"), "#ff0000"
        elif reason == t("cámara sin calibrar"):
            label, color = t("AR APROXIMADA: CAMARA SIN CALIBRAR"), "#ffc800"
        elif reason:
            label, color = t("AR APROXIMADA: ORIENTACION DE CAMARA NO FIABLE"), "#ffc800"
        else:
            label, color = "AR", "#00ff00"
        width, _ = self.ar_canvas_size
        size = max(7.0, 14 * min(1.0, scale))
        return [
            cv.Text(
                width - 16 * min(1.0, scale),
                10 * min(1.0, scale),
                f" {label} ",
                style=ft.TextStyle(size=size, color=color, bgcolor="#000000"),
                alignment=ft.Alignment.TOP_RIGHT,
            )
        ]

    # ========================================================
    # CONNECTION PROFILES / VIDEO SOURCE
    # ========================================================
    def _profile_options(self):
        return [ft.DropdownOption(key=p.id, text=p.name) for p in self.profile_store.profiles]

    def _stream_source_for(self, profile: ConnectionProfile):
        """URL RTSP del perfil, o None si el perfil no tiene vídeo."""
        video = profile.video
        return video.rtsp_url if video.mode == "rtsp" else None

    def _apply_video_source(self, profile: ConnectionProfile):
        self.live_video.set_source(
            self._stream_source_for(profile),
            profile.video.rtsp_transport,
            profile.timeouts.video_reconnect_interval_s,
            profile.timeouts.video_stale_s,
        )
        self.video_port_info_text.value = t(
            "Fuente en uso: {video_summary}", video_summary=profile.video_summary()
        )
        print(f"[VIDEO CONFIG] Fuente aplicada: {profile.video_summary()}")
        if self.live_video.transport_pending_restart:
            # libmpv takes the transport when the player is created (ui/LiveVideo.py).
            self._show_message(
                t("El transporte RTSP (TCP/UDP) nuevo se aplicará al reiniciar SafeFlight.")
            )

    def _mavlink_session_active(self) -> bool:
        dm = self.drone_manager
        return bool(dm and dm.link and dm.link.is_connected)

    def _activate_profile(self, profile: ConnectionProfile):
        """Aplica el perfil: vídeo inmediato; MAVLink en la próxima conexión."""
        self.active_profile = profile
        self.profile_dropdown.options = self._profile_options()
        self.profile_dropdown.value = profile.id
        self.conn_entry.value = profile.mavlink_connection_string()
        self.conn_semantics.value = self.conn_entry.value
        self._apply_video_source(profile)
        if (
            self._mavlink_session_active()
            and self.connected_profile_id is not None
            and self.connected_profile_id != profile.id
        ):
            self._show_message(
                t(
                    "Vídeo actualizado. La sesión MAVLink actual se mantiene; el nuevo endpoint se usará al reiniciar SafeFlight."
                ),
            )
        self._safe_page_update()

    def _on_profile_selected(self, e=None):
        if self.closing:
            return
        profile_id = str(self.profile_dropdown.value or "")
        try:
            profile = self.profile_store.select(profile_id)
            self.profile_store.save()
        except (KeyError, OSError) as exc:
            self._show_message(t("No se pudo seleccionar el perfil: {exc}", exc=exc), error=True)
            return
        self._activate_profile(profile)

    def _open_profiles_panel(self, e=None):
        if self.closing:
            return
        self._clear_keyboard_state()
        self.profiles_panel.open(self.active_profile.id)

    def _on_profile_saved(self, profile: ConnectionProfile):
        self._activate_profile(self.profile_store.active)
        self._show_message(t("Perfil '{name}' guardado y seleccionado.", name=profile.name))

    def _update_link_status(self, vehicle):
        """Muestra el tiempo desde el último HEARTBEAT recibido."""
        try:
            age = vehicle.last_heartbeat if vehicle is not None else None
        except Exception:
            age = None
        stale_after = self.active_profile.timeouts.telemetry_stale_s
        if age is None:
            text, color = t("MAVLink: sin heartbeat"), "#aaaaaa"
        elif age <= stale_after:
            text, color = t("MAVLink: OK · último heartbeat {age:.1f} s", age=age), "#4ade80"
        else:
            text, color = t("MAVLink: TELEMETRÍA OBSOLETA · {age:.1f} s", age=age), "#fb7185"
        if self.link_status_text.value != text:
            self.link_status_text.value = text
            self.link_status_text.color = color

    # ========================================================
    # VIDEO
    # ========================================================
    def _refresh_video_status(self, force=False):
        """Overlay and VÍDEO panel from what the native player reports (max. 2 updates/s)."""
        now = time.monotonic()
        if not force and now - self._video_status_last_update < 0.5:
            return
        self._video_status_last_update = now
        snap = self.live_video.snapshot()
        if snap.state != self._video_state_logged:
            self._video_state_logged = snap.state
            reason = f" · {snap.reason}" if snap.reason else ""
            print(f"[VIDEO] {snap.label} ({snap.protocol}, intento {snap.attempts}){reason}")

        self.video_status_text.value = f"● {snap.label.upper()}"
        self.video_status_text.color = snap.color
        self.video_metrics_text.value = snap.summary()

        self.video_state_text.value = f"● {snap.label}"
        self.video_state_text.color = snap.color
        self.video_summary_text.value = snap.summary()
        self.video_reason_text.value = (
            t("Motivo: {reason}", reason=snap.reason) if snap.reason else ""
        )
        self.video_reason_text.visible = bool(snap.reason)
        self.video_diag_text.value = "\n".join(
            [
                t("Fuente: {value}", value=redact_url(snap.source) if snap.source else "—"),
                f"Protocolo: {snap.protocol} · reproductor nativo (libmpv)",
                t("Intentos de conexión: {attempts}", attempts=snap.attempts),
                t(
                    "Sin imagen nueva durante más de {video_stale_s:.1f} s → 'Sin señal'",
                    video_stale_s=self.active_profile.timeouts.video_stale_s,
                ),
                t("Último error: {value}", value=snap.last_error or "—"),
            ]
        )
        self._safe_control_update(self.video_status_overlay, "video_status_overlay.update")
        self._safe_control_update(self.video_panel, "video_panel.update")

    def _toggle_video_diagnostics(self, e=None):
        self.video_diag_text.visible = not self.video_diag_text.visible
        self.btn_video_diag.content = (
            t("Ocultar diagnóstico") if self.video_diag_text.visible else t("Diagnóstico")
        )
        self._refresh_video_status(force=True)

    def _on_ar_canvas_resize(self, e):
        self.ar_canvas_size = (float(e.width), float(e.height))

    def _ar_shapes(self) -> list[cv.Shape]:
        """AR layer drawn over the video. Projection happens in a virtual 1280x720 frame
        mapped onto the canvas like the player's BoxFit.COVER (16:9 stream assumed)."""
        if not self.vr_enabled:
            return []
        dm = self.drone_manager
        vehicle = dm.link.vehicle if dm.link and dm.link.vehicle else None
        cw, ch = self.ar_canvas_size
        if vehicle is None or cw <= 0 or ch <= 0:
            return []
        fw, fh = self.ar_frame_size
        scale = max(cw / fw, ch / fh)
        ox, oy = (cw - fw * scale) / 2, (ch - fh * scale) / 2

        def oval(x, y, rx, ry, color, fill=False, stroke=1.0):
            return cv.Oval(
                ox + (x - rx) * scale,
                oy + (y - ry) * scale,
                2 * rx * scale,
                2 * ry * scale,
                paint=ft.Paint(
                    color=color,
                    style=ft.PaintingStyle.FILL if fill else ft.PaintingStyle.STROKE,
                    stroke_width=stroke * scale,
                    anti_alias=True,
                ),
            )

        def text(x, y, value, color, size, outline=False):
            shapes = []
            if outline:  # dark copy underneath keeps the label readable on any picture
                shapes.append(
                    cv.Text(
                        ox + x * scale + 1,
                        oy + y * scale + 1,
                        value,
                        style=ft.TextStyle(
                            color="#000000",
                            size=size * scale,
                            weight=ft.FontWeight.BOLD,
                        ),
                        alignment=ft.Alignment.BOTTOM_LEFT,
                    )
                )
            shapes.append(
                cv.Text(
                    ox + x * scale,
                    oy + y * scale,
                    value,
                    style=ft.TextStyle(
                        color=color,
                        size=size * scale,
                        weight=ft.FontWeight.BOLD if outline else None,
                    ),
                    alignment=ft.Alignment.BOTTOM_LEFT,
                )
            )
            return shapes

        ar_pose = self._ar_pose(vehicle)
        ar_att = self._ar_attitude(vehicle)
        shapes: list[cv.Shape] = self._ar_banner_shapes(ar_pose is not None, ar_att, scale)
        if ar_pose is None:
            return shapes

        # HOME (pinhole projection, models/ArProjection.py). Relative frame: HOME is altitude 0.
        home = self.drone_manager.home_location
        home_data = (
            arp.project(*ar_pose, home.lat, home.lon, 0.0, fw, fh, self.ar_camera, ar_att)
            if home
            else None
        )
        if home_data:
            x, y = home_data.x, home_data.y
            rx, ry = arp.marker_radii(home_data, 700, 15, 200, 3)
            shapes.append(oval(x, y, rx, ry, "#dcdcdc", fill=True))
            shapes.append(oval(x, y, rx, ry, "#000000"))
            shapes += text(x - 7, y - ry - 12, "H", "#000000", 14)
            shapes += text(x - 10, y + 30, arp.distance_label(home_data), "#ffffff", 14)

        points = (
            getattr(self.current_trajectory, "points", None) if self.current_trajectory else None
        )
        for idx, wp in enumerate(points or [], start=1):
            pixdata = arp.project(*ar_pose, wp.x, wp.y, wp.z, fw, fh, self.ar_camera, ar_att)
            if pixdata is None:
                continue
            x, y = pixdata.x, pixdata.y
            rx, ry = arp.marker_radii(pixdata, 900, 20, 250, 5)
            shapes.append(oval(x, y, rx, ry, "#00c800", fill=True))
            shapes.append(oval(x, y, rx, ry, "#00ff00", stroke=3))
            shapes.append(oval(x, y, rx + 2, ry + 2, "#00ffff", stroke=2))
            shapes += text(
                x - 20,
                y - ry - 15,
                getattr(wp, "name", None) or f"P{idx}",
                "#ffffff",
                17,
                outline=True,
            )
            shapes += text(x - 15, y + ry + 15, arp.distance_label(pixdata), "#c8ffc8", 14)
        return shapes

    async def _video_loop(self):
        """Watch the native player (status, reconnection) and redraw the AR layer."""
        while not self.closing:
            try:
                await self.live_video.poll_once()
                self._refresh_video_status()
                shapes = self._ar_shapes()
                if shapes or self.ar_canvas.shapes:
                    self.ar_canvas.shapes = shapes
                    self._safe_control_update(self.ar_canvas, "ar_canvas.update")
            except asyncio.CancelledError:
                return
            except Exception as e:
                if not self.closing:
                    print(f"Error vídeo/AR: {e}")
            await asyncio.sleep(0.1)

    # ========================================================
    # LOOP UI / TELEMETRÍA
    # ========================================================
    async def _update_ui_loop(self):
        while not self.closing:
            if not self.is_updating:
                await asyncio.sleep(0.075)
                continue

            try:
                vehicle = self.drone_manager.link.vehicle if self.drone_manager.link else None
                if vehicle:
                    v_mode = vehicle.mode.name if vehicle.mode else t("N/D")
                    is_active = bool(vehicle.armed)

                    self._refresh_control_ui(vehicle)
                    if not is_active:
                        if self._ui_flying:
                            self._set_flying(False)
                            self.speed_slider.disabled = False
                            self.alt_slider.disabled = False
                            self.alt_mode_radio.disabled = False
                            self.radio_button_constant.disabled = False
                            self.radio_button_variable.disabled = False
                            self.btn_save_traj.disabled = False
                            self.btn_load_traj.disabled = False
                            self.traj_switch.disabled = False
                            self.controlmode_radio.disabled = False
                            self.takeoff_label.value = "TAKEOFF"
                            self.btn_takeoff.bgcolor = "#3b8ed0"
                            self.land_label.value = "LAND"
                    else:
                        if not self._ui_flying and v_mode != "LAND":
                            self._set_flying(True)
                            self.btn_takeoff.disabled = True
                            self.speed_slider.disabled = True
                            self.alt_slider.disabled = True
                            self.alt_mode_radio.disabled = True
                            self.radio_button_constant.disabled = True
                            self.radio_button_variable.disabled = True
                            self.is_creating_trajectory = False
                            self.traj_switch.disabled = True
                            self.btn_save_traj.disabled = True
                            self.btn_load_traj.disabled = True
                            self.controlmode_radio.disabled = True

                            self.traj_switch.disabled = True
                            self.takeoff_label.value = t("EN VUELO")
                            self.btn_takeoff.bgcolor = "gray"
                            self.land_label.value = "LAND"

                    self._update_link_status(vehicle)
                    mode_name = vehicle.mode.name if vehicle.mode else t("N/D")
                    status_text = t(
                        "MODO: {mode_name}\nARMADO: {armed}",
                        mode_name=mode_name,
                        armed=t("SÍ") if vehicle.armed else "NO",
                    )
                    # Battery, GPS and identity for the pre-flight checks ("—" = unknown).
                    try:
                        batt = vehicle.battery
                        volt = f"{batt.voltage:.2f} V" if batt and batt.voltage is not None else "—"
                        level = (
                            f"{batt.level} %"
                            if batt and batt.level is not None and batt.level >= 0
                            else "—"
                        )
                    except Exception:
                        volt, level = "—", "—"
                    try:
                        gps = vehicle.gps_0
                        fix = gps.fix_type if gps and gps.fix_type is not None else "—"
                        sats = (
                            gps.satellites_visible
                            if gps and gps.satellites_visible is not None
                            else "—"
                        )
                    except Exception:
                        fix, sats = "—", "—"
                    ident = self.drone_manager.identity
                    sysid = ident[0] if ident else "—"
                    hb = vehicle.last_heartbeat
                    hb_text = f"{hb:.1f} s" if hb is not None else "—"
                    status_text += (
                        f"\nBAT: {volt} · {level}\nGPS fix: {fix} · sats: {sats}"
                        f"\nSYSID: {sysid} · HB: {hb_text}"
                    )
                    self.lbl_status.value = status_text
                    self.lbl_status.color = "#2ecc71" if vehicle.armed else "#e74c3c"

                    lat = vehicle.location.global_relative_frame.lat
                    lon = vehicle.location.global_relative_frame.lon
                    heading = vehicle.heading or 0
                    # print("DRONE POS:", lat, lon)
                    if lat is not None and lon is not None:
                        self._update_drone_on_map(lat, lon, heading)
                    # The map only moves to a recent 3D fix of the vehicle.
                    gps_fix = vehicle.gps_0.fix_type if vehicle.gps_0 else None
                    first_fix = self.map_follower.last_position is None
                    target = self.map_follower.update(
                        vehicle_position(lat, lon, gps_fix, self.drone_manager.gps_position_age_s())
                    )
                    if target is not None and not await self._move_map_to(target):
                        self.map_follower.centred_on = None  # retry on the next update
                    if first_fix and self.map_follower.last_position is not None:
                        self._update_map_source_text()

                    alt = max(0, vehicle.location.global_relative_frame.alt or 0)
                    self.altitude_history.append(alt)
                    if len(self.altitude_history) > 120:
                        self.altitude_history = self.altitude_history[-120:]
                    # print("ALT HIST:", self.altitude_history)
                    self._refresh_altitude_chart()

                    # HUD
                    if vehicle.armed:
                        self.lbl_arm.value = "⬤"
                        self.lbl_arm.color = "#2ecc71"
                        if self.flight_start_time is None:
                            self.flight_start_time = time.time()
                    else:
                        self.lbl_arm.value = "⬤"
                        self.lbl_arm.color = "#e74c3c"
                        self.flight_start_time = None

                    # Mode changes are events: the bar may resize at once (no sticky width).
                    self.lbl_mode.value = t(
                        "MODO: {mode}", mode=vehicle.mode.name if vehicle.mode else t("N/D")
                    )
                    alt_hud = vehicle.location.global_relative_frame.alt or 0
                    self._set_hud(self.lbl_alt_hud, f"A: {alt_hud:.1f}m")

                    if self.drone_manager.home_location:
                        dist_hud = self.get_distance_metres(
                            vehicle.location.global_relative_frame,
                            self.drone_manager.home_location,
                        )
                        self._set_hud(self.lbl_dist_hud, f"D: {dist_hud:.0f}m")

                    try:
                        vx, vy, vz = vehicle.velocity
                        if vx is None or vy is None or vz is None:
                            raise ValueError("incomplete velocity")
                        self._set_hud(self.lbl_speed, f"H: {math.hypot(vx, vy):.1f}m/s")
                        self._set_hud(self.lbl_vspeed, f"V: {-vz:+.1f}m/s")
                    except Exception:
                        self._set_hud(self.lbl_speed, "H: N/D")
                        self._set_hud(self.lbl_vspeed, "V: N/D")

                    # batt = 0
                    # try:
                    #    batt = vehicle.battery.level if vehicle.battery.level is not None else 0
                    # except Exception:
                    #    batt = 0
                    # batt_color = "#aaaaaa" if batt > 50 else "#e67e22" if batt > 20 else "#e74c3c"
                    # self.lbl_batt.value = f"BAT: {batt}%"
                    # self.lbl_batt.color = batt_color

                    if self.flight_start_time:
                        elapsed = int(time.time() - self.flight_start_time)
                        mins, secs = divmod(elapsed, 60)
                        self._set_hud(self.lbl_time, f"T: {mins:02d}:{secs:02d}")
                    else:
                        self._set_hud(self.lbl_time, "T: 00:00")

                    sats = 0
                    try:
                        sats = vehicle.gps_0.satellites_visible if vehicle.gps_0 else 0
                        sats = sats or 0
                    except Exception:
                        sats = 0
                    sat_color = "#aaaaaa" if sats >= 8 else "#e67e22" if sats >= 5 else "#e74c3c"
                    self._set_hud(self.lbl_sats, f"SAT: {sats}")
                    self.lbl_sats.color = sat_color

                    # self._safe_update_map()
                    try:
                        self._safe_page_update()
                    except Exception:
                        # WebSocketDisconnect u otro error de sesión cerrada → salir
                        self.closing = True
                        break
                    await asyncio.sleep(0.075)
            except asyncio.CancelledError:
                return
            except Exception as e:
                print(f"Error UI Loop: {e}")
                traceback.print_exc()

    # ========================================================
    # MAPA / DRON / TRAYECTORIA
    # ========================================================
    def _safe_update_map(self):
        pass

    def _build_waypoint_marker(self, p, idx: int, selected: bool = False):
        bg = "#ffd400" if selected else "#00aa00"
        fg = "#111111" if selected else "white"
        return fmap.Marker(
            coordinates=fmap.MapLatitudeLongitude(p.x, p.y),
            width=44,
            height=44,
            content=ft.GestureDetector(
                data=idx,
                mouse_cursor=ft.MouseCursor.CLICK,
                on_tap=self._select_waypoint,
                content=ft.Container(
                    bgcolor=bg,
                    border_radius=20,
                    padding=6,
                    border=ft.Border.all(2, "#333333" if selected else "#0d5f0d"),
                    content=ft.Text(
                        p.name or f"P{idx + 1}",
                        size=11,
                        color=fg,
                        weight=ft.FontWeight.BOLD,
                        text_align=ft.TextAlign.CENTER,
                    ),
                ),
            ),
        )

    def _rebuild_trajectory_layers(self):
        points = self.current_trajectory.obtain_points()
        coords = [fmap.MapLatitudeLongitude(p.x, p.y) for p in points]

        if coords:
            selected = self.selected_waypoint_index is not None
            self.trajectory_path = fmap.PolylineMarker(
                coordinates=coords,
                color="#ffff00" if selected else "#00ff00",
                border_color="#ff8800" if selected else "#003300",
                border_stroke_width=2 if selected else 1,
                stroke_width=6 if selected else 4,
            )
            self.trajectory_path_layer.polylines = [self.trajectory_path]
        else:
            self.trajectory_path = None
            self.trajectory_path_layer.polylines = []

        self.trajectory_markers = [
            self._build_waypoint_marker(
                p,
                idx,
                selected=(idx == self.selected_waypoint_index),
            )
            for idx, p in enumerate(points)
        ]
        self.trajectory_marker_layer.markers = list(self.trajectory_markers)

    def _select_waypoint(self, e):
        if self.closing:
            return
        try:
            self.selected_waypoint_index = int(e.control.data)
        except Exception:
            self.selected_waypoint_index = None

        self._rebuild_trajectory_layers()
        # self._safe_update_map()
        self._safe_page_update()

    def _update_drone_on_map(self, lat, lon, heading):
        # print("UPDATE DRONE MARKER", lat, lon)
        if self.drone_marker is None:
            self.drone_icon_container = ft.Container(
                alignment=ft.Alignment(0, 0),
                rotate=heading * math.pi / 180,  # ← heading en radianes
                content=ft.Icon(
                    ft.Icons.NAVIGATION,
                    color="#00ff99",
                    size=30,
                ),
            )
            self.drone_marker = fmap.Marker(
                coordinates=fmap.MapLatitudeLongitude(lat, lon),
                width=40,
                height=40,
                content=self.drone_icon_container,
            )
            self.drone_marker_layer.markers.append(self.drone_marker)
        else:
            if self.drone_marker is None:
                return
            self.drone_marker.coordinates = fmap.MapLatitudeLongitude(lat, lon)
            if self.drone_icon_container is not None:
                self.drone_icon_container.rotate = heading * math.pi / 180
        if not self.path_points or self._has_moved_significantly(self.path_points[-1], (lat, lon)):
            self.path_points.append((lat, lon))

            if len(self.path_points) > 1500:
                self.path_points = self.path_points[-1500:]

            if self.drone_path_layer is None:
                return
            self.drone_path_layer.polylines = [
                fmap.PolylineMarker(
                    coordinates=[fmap.MapLatitudeLongitude(p[0], p[1]) for p in self.path_points],
                    color="#ff1500",
                    stroke_width=3,
                )
            ]

    def _clear_trajectory(self, e=None):
        self.current_trajectory = Trajectory("trayectoria_mapa")
        self.selected_waypoint_index = None
        self.trajectory_path = None
        self.trajectory_markers.clear()
        self.trajectory_path_layer.polylines = []
        self.trajectory_marker_layer.markers = []
        # self._safe_update_map()
        self._safe_page_update()

    def _map_left_click_add_point(self, e):
        if self.closing:
            return
        try:
            if not self.is_creating_trajectory:
                return

            coords = getattr(e, "coordinates", None)
            if coords is None:
                print("[MAP TAP] Evento sin coordinates")
                return

            self._handle_new_map_point(coords.latitude, coords.longitude)
            print("CLICK MAP:", e)
            print("COORDS:", getattr(e, "coordinates", None))
        except Exception as ex:
            print(f"[MAP TAP ERROR] {ex}")

    def _cancel_wp_alt_dialog(self, e):
        if self.closing:
            return
        self.pending_wp_coords = None
        self.wp_alt_field.value = ""
        self.wp_popup.visible = False
        self._safe_page_update()

    def _handle_new_map_point(self, lat, lon):
        mode = self.altitude_mode

        if mode == "constant":
            if self.alt_slider.value is None:
                raise ValueError(t("Altura inválida"))
            alt = float(self.alt_slider.value)
            self._add_trajectory_point(lat, lon, alt)
        else:
            self.pending_wp_coords = (lat, lon)
            self.wp_alt_field.value = ""
            self.wp_popup.visible = True
            self._safe_page_update()

    def _confirm_wp_alt_dialog(self, e):
        if self.closing:
            return
        try:
            if not self.pending_wp_coords:
                self.wp_popup.visible = False
                self._safe_page_update()
                return

            raw = (self.wp_alt_field.value or "").strip()
            if not raw:
                self._show_message(t("Introduce una altura."), error=True)
                return

            alt = float(raw)

            lat, lon = self.pending_wp_coords
            self.pending_wp_coords = None
            self.wp_alt_field.value = ""
            self.wp_popup.visible = False
            self._safe_page_update()

            print(f"[WP CONFIRM] lat={lat}, lon={lon}, alt={alt}")
            self._add_trajectory_point(lat, lon, alt)

        except Exception as ex:
            print(f"[WP CONFIRM ERROR] {ex}")
            self._show_message(t("Altura inválida: {ex}", ex=ex), error=True)

    def _add_trajectory_point(self, lat: float, lon: float, alt: float):
        self.current_trajectory.add_point(lat, lon, alt)
        self.selected_waypoint_index = len(self.current_trajectory.obtain_points()) - 1
        self._rebuild_trajectory_layers()
        # self._safe_update_map()
        self._safe_page_update()

    # ========================================================
    # CONEXIÓN / VUELO
    # ========================================================
    def _connect_action(self, e=None):
        if self.closing:
            return
        if self.connection_thread and self.connection_thread.is_alive():
            return
        self.connect_label.value = t("CONECTANDO...")
        self.btn_connect.disabled = True
        self._safe_page_update()

        # El endpoint MAVLink procede del perfil activo (editable sin recompilar).
        profile = self.active_profile
        conn_str = profile.mavlink_connection_string()
        self.profile_dropdown.disabled = True
        self._safe_page_update()

        self.connection_stop_event.clear()
        self.connection_thread = threading.Thread(
            target=self._connection_worker,
            args=(conn_str, profile),
            name="connection-worker",
            daemon=False,
        )
        self.connection_thread.start()

    def _connection_worker(self, conn_string, profile: ConnectionProfile):
        print(f"[PROFILES] Conectando con perfil '{profile.name}' ({profile.kind}): {conn_string}")

        try:
            if self.closing or self.connection_stop_event.is_set():
                return

            if (
                self.drone_manager.link
                and self.drone_manager.link.is_connected
                and self.drone_manager.health is not None
                and self.drone_manager.health.is_alive
            ):
                print("DEBUG: La conexión global ya está establecida.")
                self._safe_run_task(self._apply_connection_success)
                return

            connected = self.drone_manager.setup_drone(
                connection_string=conn_string,
                baud_rate=profile.mavlink.baud_rate,
                heartbeat_timeout=profile.timeouts.heartbeat_timeout_s,
                connect_timeout=profile.timeouts.connect_timeout_s,
            )
            if connected:
                self.connected_profile_id = profile.id
                self._safe_run_task(self._apply_connection_success)
            else:
                self._safe_run_task(
                    self._apply_connection_error,
                    t("No s'ha pogut establir la sessio Mavlink. Revisa la IP/Port."),
                )
        except Exception as e:
            self._safe_run_task(
                self._apply_connection_error,
                t("Error critic al connectar: {e}", e=e),
            )
        finally:
            try:
                current = threading.current_thread()
                if getattr(self, "connection_thread", None) is current:
                    self.connection_thread = None
            except Exception:
                print("Error limpiando connection_thread:", sys.exc_info())
                pass

    async def _apply_connection_success(self):
        self.connect_label.value = t("CONECTADO")
        self.btn_connect.bgcolor = "#3498db"
        self.btn_takeoff.disabled = True  # locked until an operator session is authorised
        self.speed_slider.disabled = False
        self.alt_slider.disabled = False
        self.alt_mode_radio.disabled = False
        self.radio_button_constant.disabled = False
        self.radio_button_variable.disabled = False
        self.btn_save_traj.disabled = False
        self.traj_switch.disabled = False
        self.btn_load_traj.disabled = False
        self.controlmode_radio.disabled = False
        self.btn_land.disabled = True
        self.is_updating = True
        self._safe_page_update()

    async def _apply_connection_error(self, message: str):
        self._on_connection_error(message)

    def _takeoff_action(self, e=None):
        if self.drone_manager.guard.state != cg.AUTHORIZED:
            self._show_message(
                t("TAKEOFF bloqueado: autoriza primero una sesión de control."), error=True
            )
            return
        if self.takeoff_thread and self.takeoff_thread.is_alive():
            return
        self._reset_session_ui()
        self.btn_takeoff.disabled = True
        self.speed_slider.disabled = True
        self.alt_slider.disabled = True
        self.alt_mode_radio.disabled = True
        self.radio_button_constant.disabled = True
        self.radio_button_variable.disabled = True

        self.traj_switch.value = False
        self.takeoff_stop_event.clear()
        self.is_creating_trajectory = False
        self.traj_switch.disabled = True
        self.btn_save_traj.disabled = True
        self.btn_load_traj.disabled = True
        self.controlmode_radio.disabled = True
        self.takeoff_label.value = t("EN PROCESO...")
        self.btn_takeoff.bgcolor = "gray"
        self._safe_page_update()

        try:
            target_alt = float(self.alt_slider.value) if self.alt_slider.value is not None else 2.5
        except Exception:
            target_alt = 2.5

        def takeoff_sequence():
            try:
                if self.takeoff_stop_event.is_set() or self.closing:
                    return
                success = self.drone_manager.arm_and_takeoff_safe(
                    target_alt,
                    mode="GUIDED",
                    stop_event=self.takeoff_stop_event,
                    closing_checker=lambda: self.closing,
                )

                if self.takeoff_stop_event.is_set() or self.closing:
                    return

                async def apply_result():
                    if self.takeoff_stop_event.is_set() or self.closing:
                        return
                    hover_only = self.selected_control_mode == DroneManager.CONTROL_TRAJECTORY and (
                        not self.current_trajectory or not self.current_trajectory.points
                    )
                    if success and hover_only:
                        self._show_message(
                            t("Despegue completado: estacionario en GUIDED (sin trayectoria).")
                        )
                        self.takeoff_label.value = t("EN VUELO")
                    elif success:
                        try:
                            task = self.drone_manager.start_selected_controller(
                                self.current_trajectory
                            )
                            if task is False:
                                self._show_message(
                                    t("No se pudo activar el modo de control seleccionado."),
                                    error=True,
                                )
                        except Exception as ex:
                            self._show_message(
                                t("Error iniciando control: {ex}", ex=ex), error=True
                            )
                        self.land_label.value = "LAND"
                        self.takeoff_label.value = t("EN VUELO")
                    else:
                        self.btn_takeoff.disabled = False
                        self.speed_slider.disabled = False
                        self.alt_slider.disabled = False
                        self.alt_mode_radio.disabled = False
                        self.radio_button_constant.disabled = False
                        self.radio_button_variable.disabled = False
                        self.btn_save_traj.disabled = False
                        self.btn_load_traj.disabled = False
                        self.controlmode_radio.disabled = False
                        self.traj_switch.disabled = False
                        self.takeoff_label.value = "TAKEOFF"
                        self.btn_takeoff.bgcolor = "#3b8ed0"
                        self._show_message(
                            t(
                                "Despegue detenido: {value}",
                                value=self.drone_manager.last_error or t("sin confirmación"),
                            ),
                            error=True,
                        )
                    self._safe_page_update()

                self._safe_run_task(apply_result)
            finally:
                pass

        self.takeoff_thread = threading.Thread(
            target=takeoff_sequence,
            name="takeoff-sequence",
            daemon=False,
        )
        self.takeoff_thread.start()

    def _land_action(self, e=None):
        if self.closing:
            return
        if self.takeoff_stop_event:
            self.takeoff_stop_event.set()
        self._clear_keyboard_state()
        self._run_flight_command("LAND", self.drone_manager.land)

    def _rtl_action(self, e=None):
        if self.closing:
            return
        if self.takeoff_stop_event:
            self.takeoff_stop_event.set()
        self._clear_keyboard_state()
        self._run_flight_command("RTL", self.drone_manager.return_to_launch)

    def _run_flight_command(self, label, action):
        """Runs a blocking manager command off the UI thread and reports the result."""

        def worker():
            ok = action()
            if ok:
                msg = t("{label} confirmado por el autopiloto.", label=label)
            else:
                msg = t(
                    "{label} no ejecutado: {last_error}",
                    label=label,
                    last_error=self.drone_manager.last_error,
                )
            self._safe_run_task(self._async_message, msg, not ok)

        threading.Thread(target=worker, name=f"cmd-{label.lower()}", daemon=True).start()

    async def _async_message(self, message, error=False):
        self._show_message(message, error=error)

    # ========================================================
    # CONTROL SESSION (CommandGuard)
    # ========================================================
    def _set_flying(self, flying):
        self._ui_flying = bool(flying)
        self.btn_takeoff.content = t("EN VUELO") if flying else "TAKEOFF"

    def _refresh_control_ui(self, vehicle=None):
        guard = self.drone_manager.guard
        authorized = guard.state == cg.AUTHORIZED
        emergency = guard.state in (cg.AUTHORIZED, cg.SUSPENDED)
        self.control_status_text.value = guard.status_text()
        self.control_status_text.color = {cg.AUTHORIZED: "#fb7185", cg.SUSPENDED: "#e67e22"}.get(
            guard.state, "#f0b429"
        )
        connected = bool(self.drone_manager.link and self.drone_manager.link.is_connected)
        self.btn_authorize.disabled = not connected or authorized
        self.btn_revoke.disabled = guard.state == cg.MONITOR
        flying = self._ui_flying
        busy = bool(self.takeoff_thread and self.takeoff_thread.is_alive())
        self.btn_takeoff.disabled = not authorized or flying or busy
        self.btn_land.disabled = not emergency
        self.btn_rtl.disabled = not emergency
        self.radio_keyboard.disabled = not authorized
        if not authorized and self.controlmode_radio.value == DroneManager.CONTROL_KEYBOARD:
            self.controlmode_radio.value = DroneManager.CONTROL_TRAJECTORY
            self.drone_manager.select_control_mode(DroneManager.CONTROL_TRAJECTORY)
            self.selected_control_mode = DroneManager.CONTROL_TRAJECTORY

    def _build_authorize_dialog(self):
        self.auth_identity_text = ft.Text("", color="white", size=13, selectable=True)
        self.auth_checks = [
            ft.Checkbox(label=text, value=False)
            for text in (
                t("Piloto con mando RC presente y control manual verificado"),
                t("Zona despejada; hélices, estructura y batería inspeccionadas"),
                t("Comprobaciones pre-arm del autopiloto sin errores"),
                t("Failsafes del autopiloto configurados (RC, batería, GCS)"),
                t("Autorizo esta sesión de pruebas (caduca a los 20 min)"),
            )
        ]
        # SITL variant: offered ONLY when the link proves an ArduPilot simulator (safeflight.safety.simulation_provenance).
        # It replaces the physical items (RC pilot, propellers/airframe) by explicit simulation items; the
        # autopilot conditions (disarmed, pre-arm, GCS failsafe) are still enforced by CommandGuard.
        self.auth_sitl = False
        self.auth_checks_hw = self.auth_checks
        self.auth_checks_sitl = [
            ft.Checkbox(label=text, value=False, visible=False)
            for text in (
                t(
                    "SIMULACIÓN: el enlace prueba un ArduPilot SITL (AUTOPILOT_VERSION de SITL, SIM_SPEEDUP, origen local, un solo autopiloto)"
                ),
                t(
                    "Ningún vehículo físico (Cube Orange, Raspberry Pi, radio) está conectado a este equipo durante la prueba"
                ),
                t("Comprobaciones pre-arm del autopiloto simulado sin errores"),
                t("Failsafe de estación de tierra del autopiloto simulado activo"),
                t("Autorizo esta sesión de pruebas EN SIMULACIÓN (caduca a los 20 min)"),
            )
        ]
        self.auth_provenance_text = ft.Text("", size=12, color="#93c5fd", selectable=True)
        self.auth_sysid_field = ft.TextField(
            label=t("Escribe el SYSID del vehículo"),
            width=260,
            dense=True,
            bgcolor="#1b1b1b",
            color="white",
        )
        self.auth_error_text = ft.Text("", color="#fb7185", size=12)
        self.auth_dialog = ft.Container(
            visible=False,
            expand=True,
            bgcolor="#000000b0",
            alignment=ft.Alignment(0, 0),
            content=ft.Container(
                width=620,
                padding=20,
                border_radius=12,
                bgcolor="#202020",
                border=ft.Border.all(1, "#fb7185"),
                content=ft.Column(
                    tight=True,
                    spacing=10,
                    scroll=ft.ScrollMode.AUTO,
                    controls=[
                        ft.Text(
                            t("Autorizar sesión de control"),
                            size=20,
                            weight=ft.FontWeight.BOLD,
                            color="white",
                        ),
                        ft.Text(
                            t(
                                "Permite enviar comandos de vuelo (ARM, TAKEOFF, LAND, RTL, movimiento) a este vehículo. Las comprobaciones del autopiloto no se omiten."
                            ),
                            color="#aaaaaa",
                            size=12,
                        ),
                        self.auth_identity_text,
                        self.auth_provenance_text,
                        *self.auth_checks,
                        *self.auth_checks_sitl,
                        self.auth_sysid_field,
                        self.auth_error_text,
                        ft.Row(
                            alignment=ft.MainAxisAlignment.END,
                            controls=[
                                ft.TextButton(t("Cancelar"), on_click=self._close_authorize_dialog),
                                ft.Button(
                                    t("Autorizar"),
                                    bgcolor="#c0392b",
                                    color="white",
                                    on_click=self._confirm_authorize,
                                ),
                            ],
                        ),
                    ],
                ),
            ),
        )
        return self.auth_dialog

    def _open_authorize_dialog(self, e=None):
        snap = self.drone_manager.snapshot()
        vehicle = self.drone_manager.link.vehicle if self.drone_manager.link else None
        version = str(getattr(vehicle, "version", "")) if vehicle else ""
        age = f"{snap.heartbeat_age_s:.1f} s" if snap.heartbeat_age_s is not None else "—"
        self.auth_identity_text.value = t(
            "Vehículo: SYSID {system_id} · COMPID {component_id} · tipo MAV {vehicle_type} · {version}\nModo {mode} · {value} · GPS fix {gps_fix} ({satellites} sats) · último heartbeat {age}",
            system_id=snap.system_id,
            component_id=snap.component_id,
            vehicle_type=snap.vehicle_type,
            version=version,
            mode=snap.mode,
            value="ARMADO" if snap.armed else "desarmado",
            gps_fix=snap.gps_fix,
            satellites=snap.satellites,
            age=age,
        )
        self.drone_manager.request_provenance()
        verdict, evidence = self.drone_manager.provenance()
        self.auth_sitl = verdict.verified
        for box in self.auth_checks_hw:
            box.visible = not self.auth_sitl
        for box in self.auth_checks_sitl:
            box.visible = self.auth_sitl
        if self.auth_sitl:
            system_id = verdict.system[0] if verdict.system else t("N/D")
            self.auth_provenance_text.value = t(
                "SIMULACIÓN SITL VERIFICADA (SYSID {value}): board/vendor/product/uid = 0, SIM_SPEEDUP = {sim_speedup}, origen {sorted}. Pre-arm {value2} · FS_GCS_ENABLE = {fs_gcs_enable}",
                value=system_id,
                sim_speedup=evidence.sim_speedup,
                sorted=sorted(evidence.source_hosts),
                value2="OK" if evidence.prearm_ok else t("NO superado"),
                fs_gcs_enable=evidence.fs_gcs_enable,
            )
        else:
            self.auth_provenance_text.value = (
                t("Vehículo tratado como HARDWARE (")
                + verdict.status
                + "): "
                + "; ".join(verdict.reasons)
            )
        for box in self.auth_checks_hw + self.auth_checks_sitl:
            box.value = False
        self.auth_sysid_field.value = ""
        self.auth_error_text.value = ""
        self._clear_keyboard_state()
        self.auth_dialog.visible = True
        self._safe_page_update()

    def _close_authorize_dialog(self, e=None):
        self.auth_dialog.visible = False
        self._safe_page_update()

    def _confirm_authorize(self, e=None):
        if self.auth_sitl:
            decision = self.drone_manager.guard.authorize_simulation(
                [bool(box.value) for box in self.auth_checks_sitl],
                str(self.auth_sysid_field.value or ""),
            )
        else:
            decision = self.drone_manager.guard.authorize(
                [bool(box.value) for box in self.auth_checks_hw],
                str(self.auth_sysid_field.value or ""),
            )
        if not decision:
            self.auth_error_text.value = decision.reason
            self._safe_page_update()
            return
        self.auth_dialog.visible = False
        self._refresh_control_ui()
        self._show_message(t("Sesión de control autorizada. Los comandos se registran en el log."))
        self._safe_page_update()

    def _revoke_session(self, e=None):
        self.drone_manager.guard.revoke(t("Revocada por el operador"))
        self._refresh_control_ui()
        self._show_message(t("Sesión de control revocada: solo monitorización."))
        self._safe_page_update()

    # ========================================================
    # ARCHIVOS
    # ========================================================
    async def _save_trajectory_to_file(self, e=None):
        if not self.current_trajectory or not self.current_trajectory.points:
            self._show_message(t("No hay puntos en la trayectoria actual."), error=True)
            return

        try:
            data = self.current_trajectory.to_dict()
            payload = json.dumps(data, indent=2).encode("utf-8")

            file_path = await self.file_picker.save_file(
                dialog_title=t("Guardar trayectoria"),
                file_name="trajectory.json",
                file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=["json"],
                src_bytes=payload if self.page.web else None,
            )

            if self.page.web:
                self._show_message(t("Trayectoria descargada correctamente."))
                return

            if not file_path:
                self._show_message(t("Guardado cancelado."), error=True)
                return

            with open(file_path, "wb") as f:
                f.write(payload)

            self._show_message(t("Trayectoria guardada correctamente."))

        except Exception as ex:
            self._show_message(t("Error al guardar archivo: {ex}", ex=ex), error=True)

    async def _load_trajectory_from_file(self, e=None):
        if self.closing:
            return

        try:
            files = await self.file_picker.pick_files(
                dialog_title=t("Importar trayectoria"),
                with_data=True,
                allow_multiple=False,
                allowed_extensions=["json"],
            )

            if not files:
                self._show_message(t("No se seleccionó ningún archivo."), error=True)
                return

            selected = files[0]

            if self.page.web:
                if not selected.bytes:
                    self._show_message(t("No se pudo leer el contenido del archivo."), error=True)
                    return
                data = json.loads(selected.bytes.decode("utf-8"))
            else:
                if not selected.path:
                    self._show_message(t("No se pudo leer el contenido del archivo."), error=True)
                    return
                with open(selected.path, encoding="utf-8") as f:
                    data = json.load(f)

            self.current_trajectory = Trajectory.from_dict(data)
            points = self.current_trajectory.obtain_points()
            self.selected_waypoint_index = len(points) - 1 if points else None
            self._rebuild_trajectory_layers()
            self._safe_page_update()
            self._show_message(t("Trayectoria importada correctamente."))

        except Exception as ex:
            self._show_message(t("Error de archivo: {ex}", ex=ex), error=True)

    def _on_file_picker_result(self, e):
        if self.closing:
            return
        action = self.pending_file_action
        self.pending_file_action = None

        try:
            print(f"File Picker Result: action={action}, e={e}")
            if action == "save_trajectory":
                if not getattr(e, "path", None):
                    self._show_message(t("No se recibió ruta de guardado."), error=True)
                    return
                file_path = e.path
                data = self.current_trajectory.to_dict()
                with open(file_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2)
                self._show_message(t("Trayectoria guardada correctamente."))

            elif action == "load_trajectory":
                if not e.files:
                    self._show_message(t("No se seleccionó ningún archivo."), error=True)
                    return
                selected = e.files[0]
                if self.page.web:
                    if not selected.bytes:
                        self._show_message(
                            t("No se pudo leer el contenido del archivo."), error=True
                        )
                        return
                    data = json.loads(selected.bytes.decode("utf-8"))
                else:
                    with open(selected.path, encoding="utf-8") as f:
                        data = json.load(f)

                self.current_trajectory = Trajectory.from_dict(data)
                points = self.current_trajectory.obtain_points()
                self.selected_waypoint_index = len(points) - 1 if points else None
                self._rebuild_trajectory_layers()
                # self._safe_update_map()
                self._safe_page_update()
                self._show_message(t("Trayectoria importada correctamente."))

        except Exception as ex:
            self._show_message(t("Error de archivo: {ex}", ex=ex), error=True)

    # ========================================================
    # MISIÓN .plan (solo visualización, sin transferencia)
    # ========================================================
    MISSION_STATUS_COLORS: ClassVar[dict[str, str]] = {
        mplan.PENDING: "#facc15",
        mplan.SIM_VALIDATED: "#22c55e",
        mplan.REJECTED: "#ef4444",
        mplan.AWAITING_FIELD_AUTH: "#60a5fa",
    }

    async def _import_mission_plan(self, e=None):
        if self.closing:
            return
        try:
            files = await self.file_picker.pick_files(
                dialog_title=t("Importar misión QGroundControl (.plan)"),
                with_data=bool(self.page.web),
                allow_multiple=False,
                file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=["plan"],
            )
            if not files:
                return
            selected = files[0]
            if self.page.web:
                data = selected.bytes or b""
            else:
                if not selected.path:
                    raise ValueError(t("No se pudo leer el contenido del archivo."))
                with open(selected.path, "rb") as f:
                    data = f.read()
            plan = mplan.parse_plan_bytes(data, source_name=selected.name)
        except Exception as ex:
            self._show_message(t("No se pudo leer el archivo: {ex}", ex=ex), error=True)
            return

        self.mission_plan = plan
        self.mission_result = None  # a result belongs to one exact plan
        print(
            f"[MISION] {plan.source_name} sha256={plan.sha256} estado={plan.status} "
            f"errores={len(plan.errors)} avisos={len(plan.warnings)} · {plan.summary()}",
            flush=True,
        )
        for issue in plan.issues:
            print(f"[MISION]   {issue.severity}: {issue}", flush=True)

        self._render_mission_plan()
        view = mplan.fit_view(plan)
        if view is not None:
            # Centring on the mission is a deliberate view change: stop following the drone.
            if self.map_follower.user_moved_map():
                self.follow_drone_switch.value = False
            self._update_map_source_text(t("centrado en la misión"))
            await self._move_map_to(view)
        self._safe_page_update()
        if plan.errors:
            self._show_message(
                t("Misión rechazada: {len} error(es). Revisa el panel.", len=len(plan.errors)),
                error=True,
            )
        else:
            self._show_message(
                t("Misión importada y validada (pendiente de simulación). No se ha enviado nada.")
            )

    async def _import_sitl_result(self, e=None):
        """Reads a SITL result for the loaded plan. Display only: it never enables any command."""
        if self.closing or self.mission_plan is None:
            return
        try:
            files = await self.file_picker.pick_files(
                dialog_title=t("Importar resultado SITL (result.json)"),
                with_data=bool(self.page.web),
                allow_multiple=False,
                file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=["json"],
            )
            if not files:
                return
            selected = files[0]
            # Read on every import (rotations apply without restarting); never logged or stored.
            key, key_note = sitl_trust.load_key()
            verifier = sitl_trust.make_verifier(key)
            if self.page.web:
                # No file system access: evidence cannot be verified, the result stays unverified.
                result = sitl.assess(
                    selected.bytes or b"", self.mission_plan, None, selected.name, verifier
                )
            else:
                result = sitl.load_result(selected.path, self.mission_plan, verifier)
            del key
        except Exception as ex:
            self._show_message(t("No se pudo leer el resultado: {ex}", ex=ex), error=True)
            return

        self.mission_result = result
        status = sitl.mission_status(self.mission_plan, result)
        print(
            f"[SITL] {result.source_name} sha256={result.result_sha256} run={result.run_id or '?'} "
            f"sintetico={result.synthetic} procedencia_verificada={result.provenance_verified} "
            f"resultado={result.outcome} estado_mision={status}",
            flush=True,
        )
        print(f"[SITL]   procedencia: {result.provenance_note} · {key_note}", flush=True)
        for reason in result.rejections:
            print(f"[SITL]   rechazo: {reason}", flush=True)
        for reason in result.pending_reasons:
            print(f"[SITL]   pendiente: {reason}", flush=True)
        for ev in result.evidence:
            print(f"[SITL]   evidencia {ev.state}: {ev.path} {ev.detail}", flush=True)

        self._render_mission_plan()
        self._safe_page_update()
        self._show_message(
            sitl.OUTCOME_LABELS[result.outcome] + ".",
            error=result.outcome in (sitl.RESULT_REJECTED, sitl.FAILED, sitl.UNTRUSTED_FAIL),
        )

    def _clear_mission_plan(self, e=None):
        self.mission_plan = None
        self.mission_result = None
        self._render_mission_plan()
        self._safe_page_update()

    @staticmethod
    def _sitl_result_lines(r):
        lines = []
        if r.synthetic:
            lines.append(
                t("⚠ RESULTADO SINTÉTICO DE PRUEBA: solo prueba el lector, no valida la misión.")
            )
        elif not r.provenance_verified:
            lines.append(
                t(
                    "⚠ Procedencia no verificada ({provenance_note}). No cambia el estado de la misión.",
                    provenance_note=r.provenance_note,
                )
            )
        else:
            lines.append(
                t(
                    "✔ Procedencia: {provenance_note}. Autentica el resultado con la clave compartida; no demuestra por sí solo que Gazebo ejecutara la misión.",
                    provenance_note=r.provenance_note,
                )
            )
        lines += [f"✖ {x}" for x in r.rejections] + [f"⚠ {x}" for x in r.pending_reasons]
        if r.run_id:
            lines.append(
                t(
                    "Ejecución {run_id} · {value} · {value2} · {created_at}",
                    run_id=r.run_id,
                    value=r.vehicle_id or "?",
                    value2=r.simulator or "?",
                    created_at=r.created_at,
                )
            )
        if r.verdict:
            lines.append(
                t(
                    "Veredicto {upper} · ejecución {execution_status}",
                    upper=r.verdict.upper(),
                    execution_status=r.execution_status,
                )
            )
        lines += [f"  · {x}" for x in r.verdict_reasons]
        if r.transformed:
            lines += [f"  ↻ {x}" for x in r.transformations]
        marks = {"pass": "✔", "fail": "✖", "not_evaluated": "–"}
        for c in r.criteria:
            measured = f" {c['measured']}{c.get('unit', '')}" if "measured" in c else ""
            limit = (
                t(" (límite {threshold}{get})", threshold=c["threshold"], get=c.get("unit", ""))
                if "threshold" in c
                else ""
            )
            lines.append(f"{marks[c['result']]} {c['id']}{measured}{limit}")
        for name, m in r.metrics.items():
            lines.append(f"  {name}: {m['value']:g} {m['unit']}")
        ev_marks = {
            sitl.EV_OK: "✔",
            sitl.EV_MISMATCH: "✖",
            sitl.EV_BAD_PATH: "✖",
            sitl.EV_MISSING: "?",
            sitl.EV_NOT_CHECKED: "?",
        }
        for ev in r.evidence:
            lines.append(
                t(
                    "{value} evidencia {path} ({state})",
                    value=ev_marks[ev.state],
                    path=ev.path,
                    state=ev.state,
                )
            )
        lines.append(t("resultado sha256 {value}…", value=r.result_sha256[:16]))
        lines.append(t("Un resultado importado no autoriza ninguna ejecución física."))
        return lines

    def _render_mission_plan(self):
        plan = self.mission_plan
        result = self.mission_result
        self.btn_clear_plan.disabled = plan is None
        self.btn_import_result.disabled = plan is None
        self.mission_result_title.visible = result is not None
        self.mission_result_text.visible = result is not None
        if plan is None:
            self.mission_path_layer.polylines = []
            self.mission_marker_layer.markers = []
            self.mission_status_text.value = t("Sin misión cargada")
            self.mission_status_text.color = "#aaaaaa"
            self.mission_summary_text.visible = False
            self.mission_issues_text.visible = False
            return

        status = sitl.mission_status(plan, result)
        color = self.MISSION_STATUS_COLORS[status]
        label = mplan.STATUS_LABELS[status]
        if (
            status == mplan.PENDING
            and result is not None
            and result.outcome != sitl.RESULT_REJECTED
        ):
            label = t("Pendiente de validación SITL real")
        self.mission_status_text.value = f"● {label}"
        self.mission_status_text.color = color
        self.mission_summary_text.value = f"{plan.source_name}\n{plan.summary()}"
        self.mission_summary_text.visible = True
        lines = []
        if plan.rejection_kind:
            lines.append(mplan.REJECTION_LABELS[plan.rejection_kind] + ":")
        lines += [f"✖ {i}" for i in plan.errors] + [f"⚠ {i}" for i in plan.warnings]
        if not lines:
            lines = [t("✔ Formato, comandos y vehículo verificados.")]
        lines.append(f"sha256 {plan.sha256[:16]}…")
        self.mission_issues_text.value = "\n".join(lines)
        self.mission_issues_text.visible = True

        if result is not None:
            outcome_colors = {
                sitl.VALIDATED: "#22c55e",
                sitl.FAILED: "#ef4444",
                sitl.UNTRUSTED_PASS: "#a3e635",
                sitl.UNTRUSTED_FAIL: "#fb923c",
                sitl.SYNTHETIC_PASS: "#c084fc",
                sitl.SYNTHETIC_FAIL: "#c084fc",
                sitl.UNVERIFIED: "#facc15",
                sitl.RESULT_REJECTED: "#f97316",
            }
            self.mission_result_title.value = sitl.OUTCOME_LABELS[result.outcome]
            self.mission_result_title.color = outcome_colors[result.outcome]
            self.mission_result_text.value = "\n".join(self._sitl_result_lines(result))

        line_color = {mplan.REJECTED: "#f97316", mplan.SIM_VALIDATED: "#22c55e"}.get(
            status, "#06b6d4"
        )

        def latlon(p):
            return fmap.MapLatitudeLongitude(p[0], p[1])

        polylines = []
        if len(plan.path()) > 1:
            polylines.append(
                fmap.PolylineMarker(
                    coordinates=[latlon(p) for p in plan.path()],
                    color=line_color,
                    border_color="#0b1220",
                    border_stroke_width=1,
                    stroke_width=4,
                )
            )
        if plan.return_leg():
            polylines.append(
                fmap.PolylineMarker(
                    coordinates=[latlon(p) for p in plan.return_leg()],
                    color="#94a3b8",
                    stroke_width=2,
                    stroke_pattern=fmap.DashedStrokePattern(segments=[8, 6]),
                )
            )
        self.mission_path_layer.polylines = polylines

        markers = []
        if plan.home:
            markers.append(self._mission_marker(plan.home[:2], "H", "#f59e0b", "#111111"))
        for it in plan.waypoints:
            markers.append(self._mission_marker(it.position, str(it.seq), line_color, "#0b1220"))
        self.mission_marker_layer.markers = markers

    @staticmethod
    def _mission_marker(position, label, bg, fg):
        return fmap.Marker(
            coordinates=fmap.MapLatitudeLongitude(position[0], position[1]),
            width=26,
            height=26,
            content=ft.Container(
                bgcolor=bg,
                border_radius=13,
                border=ft.Border.all(2, "#0b1220"),
                alignment=ft.Alignment(0, 0),
                content=ft.Text(label, size=10, color=fg, weight=ft.FontWeight.BOLD),
            ),
        )

    # ========================================================
    # CIERRE / RESET
    # ========================================================
    def _reset_session_ui(self):
        self.path_points = []
        self.altitude_history = []
        if self.drone_path_layer is not None:
            self.drone_path_layer.polylines = []
        self.drone_marker_layer.markers = []
        self.drone_marker = None
        self._refresh_altitude_chart()
        # ._safe_update_map()
        self._safe_page_update()

    def _on_connection_error(self, message):
        self.connect_label.value = t("CONECTAR")
        self.btn_connect.disabled = False
        self.btn_connect.bgcolor = "#28a745"
        self.profile_dropdown.disabled = False
        self.link_status_text.value = t("MAVLink: error de conexión")
        self.link_status_text.color = "#fb7185"
        self._safe_page_update()
        self._show_message(message, error=True)
        print(f"DEBUG: {message}")
        self._clear_keyboard_state()

    def _on_closing(self, reason="unknown"):
        with self._shutdown_lock:
            if self._shutdown_done:
                return
            self._shutdown_done = True

        print(f"SESIÓN CERRADA ({reason}) - limpiando recursos...")
        _ui_session.release(self.page)
        self.closing = True
        self.is_updating = False
        if getattr(self, "live_video", None):
            self.live_video.close()
        self._kb_thread_running = False

        try:
            if getattr(self, "takeoff_stop_event", None):
                self.takeoff_stop_event.set()
        except Exception as e:
            print(f"Error takeoff_stop_event.set(): {e}")

        try:
            if getattr(self, "connection_stop_event", None):
                self.connection_stop_event.set()
        except Exception as e:
            print(f"Error connection_stop_event.set(): {e}")

        self._clear_keyboard_state()

        # 1) cancelar tasks async de Flet
        for task_name in ("video_task", "ui_task"):
            task = getattr(self, task_name, None)
            if task:
                try:
                    task.cancel()
                except Exception as e:
                    print(f"Error cancelando {task_name}: {e}")
                setattr(self, task_name, None)

        # 2) Closing or reloading the UI page must never abandon a vehicle that is armed or under a control
        #    session: the link, its supervision and the global DroneManager stay alive so that the reconnected
        #    page can attach again (CONECTAR reuses the global link). Movement controllers stop (the vehicle
        #    holds in GUIDED) and the session is SUSPENDED: only LAND/RTL until a new authorisation. No command
        #    is sent by this path. (SITL incident 26/11/2026: a page "close" right after the last waypoint
        #    destroyed the link while the vehicle hovered armed.)
        if self.drone_manager.retain_link_on_ui_close(reason):
            print(
                "Cierre de la interfaz con el vehículo armado o con sesión de control: se conserva el enlace "
                "MAVLink y la supervisión; sesión SUSPENDIDA (solo LAND/RTL). Pulsa CONECTAR para recuperarlo."
            )
            print("Limpieza de la interfaz finalizada (DroneManager conservado).")
            return
        try:
            health = self.drone_manager.health
            if health is not None:
                # Detiene el monitor para que el cierre de la interfaz no
                # dispare el callback de pérdida de enlace (sin comandos).
                health.stop()
        except Exception as e:
            print(f"Error health.stop(): {e}")

        try:
            keyboard = self.drone_manager.kb_controller
            if keyboard is not None:
                keyboard.stop()
        except Exception as e:
            print(f"Error kb_controller.stop(): {e}")

        # 3) desconexión MAVLink completa
        print(
            "Cerrando la interfaz y limpiando conexiones locales; no se envían comandos de vuelo."
        )

        # Cerrar la interfaz no debe enviar comandos de vuelo.
        # El control del vehículo y sus failsafes se gestionan
        # independientemente del cierre de SafeFlight.

        # 5) join threads
        try:
            thread = getattr(self, "_kb_thread", None)
            if thread is not None and thread.is_alive():
                thread.join(timeout=2)
        except Exception as e:
            print(f"Error join kb_thread: {e}")

        try:
            thread = getattr(self, "takeoff_thread", None)
            if thread is not None and thread.is_alive():
                thread.join(timeout=3)
        except Exception as e:
            print(f"Error join takeoff_thread: {e}")

        try:
            thread = getattr(self, "connection_thread", None)
            if thread is not None and thread.is_alive():
                thread.join(timeout=3)
        except Exception as e:
            print(f"Error join connection_thread: {e}")

        print("Cierre de la interfaz: limpiando recursos...")

        try:
            self.destroy_global_drone_manager()
        except Exception as e:
            print(f"Error limpiando DroneManager: {e}")

        print("Limpieza de DroneManager finalizada.")

    def destroy_global_drone_manager(self):
        global _g_drone_manager

        dm = _g_drone_manager
        if dm is None:
            return

        try:
            keyboard = dm.kb_controller
            if keyboard is not None:
                keyboard.stop()
        except Exception:
            print("Error deteniendo kb_controller:", sys.exc_info())
            pass

        try:
            link = dm.link
            if link is not None:
                try:
                    vehicle = link.vehicle
                    if vehicle is not None:
                        vehicle.close()
                except Exception:
                    print("Error cerrando vehicle:", sys.exc_info())
                    pass

                # DroneConnection has no close(); the vehicle was closed above.
                link.vehicle = None
                link.is_connected = False
        except Exception:
            print("Error limpiando link:", sys.exc_info())
            pass

        with contextlib.suppress(Exception):
            dm.link = None

        try:
            dm.home_location = None
        except Exception:
            print("Error limpiando home_location:", sys.exc_info())
            pass

        _g_drone_manager = None
        self.is_updating = False
        self.drone_marker = None
        self.drone_path_layer = None
        self.flight_start_time = None
        self.path_points: list[tuple[float, float]] = []
        self.last_heading = -1
        self.altitude_history: list[float] = []
        self.is_video_main = False
        self.map_follower.reset()
        self.drone_icon_container = None
        print("✓ DroneManager global destruido")

    # UTILIDADES UI
    # ========================================================
    def _show_message(self, message: str, error: bool = False):
        self.snack.content = ft.Text(message, color="white")
        self.snack.bgcolor = "#c0392b" if error else "#2d89ef"
        self.snack.open = True
        self._safe_page_update()

    def _refresh_altitude_chart(self):
        if not self.altitude_history:
            points = [fch.LineChartDataPoint(0, 0)]
            min_y = -0.5
            max_y = 5
            max_x = 10
        else:
            sliced = self.altitude_history[-120:]
            points = [fch.LineChartDataPoint(i, float(v)) for i, v in enumerate(sliced)]
            data_min = min(sliced)
            data_max = max(sliced)
            margin = max(0.5, (data_max - data_min) * 0.15)
            min_y = data_min - margin
            max_y = data_max + margin
            max_x = max(1, len(sliced) - 1)

        self.alt_chart.data_series = [
            fch.LineChartData(
                points=points,  # ← "points" en vez de "data"
                stroke_width=3,  # ← más gruesa
                color="#3498db",
                curved=True,  # ← suavizada
                rounded_stroke_cap=True,  # ← extremos redondeados
                point=fch.ChartCirclePoint(radius=1, color="#3498db"),  # ← puntos
            )
        ]
        self.alt_chart.min_y = min_y
        self.alt_chart.max_y = max_y
        self.alt_chart.min_x = 0
        self.alt_chart.max_x = max_x
        try:
            self._safe_control_update(self.alt_chart, "alt_chart.update")
        except Exception as e:
            print("UI update failed:", e)

    # ========================================================
    # CÁLCULOS / LÓGICA
    # ========================================================
    def _has_moved_significantly(self, p1, p2):
        return abs(p1[0] - p2[0]) > 0.000005 or abs(p1[1] - p2[1]) > 0.000005

    def get_distance_metres(self, loc1, loc2):
        dlat = loc2.lat - loc1.lat
        dlong = loc2.lon - loc1.lon
        return math.sqrt((dlat * 111319.5) ** 2 + (dlong * 111319.5) ** 2)

    def _ui_gone(self, origin: str, exc: Exception | None = None):
        if self.closing:
            return False
        print(f"[UI CLOSED] {origin}: {exc}")
        self._on_closing(origin)
        return False

    def _safe_page_update(self):
        if self.closing:
            return False
        try:
            self.page.update()
            return True
        except Exception as e:
            return self._ui_gone("page.update", e)

    def _update_profiles_panel(self) -> None:
        """Adapt the guarded update helper to the panel's no-return callback API."""
        self._safe_page_update()

    def _safe_control_update(self, control, name="control.update"):
        if self.closing:
            return False
        try:
            control.update()
            return True
        except Exception as e:
            return self._ui_gone(name, e)

    def _safe_run_task(self, coro, *args, **kwargs):
        if self.closing:
            return None
        try:
            return self.page.run_task(coro, *args, **kwargs)
        except Exception as e:
            self._ui_gone("page.run_task", e)
            return None


def _show_session_busy(page: ft.Page):
    """Browser tab that arrived while another one owns the UI: wait, never attach."""

    def retry(e=None):
        if _ui_session.acquire(page):
            page.controls.clear()
            page.update()
            SafeFlightApp(page)
        else:
            status.value = t("Sigue habiendo otra sesión abierta.")
            page.update()

    status = ft.Text("", color="#fbbf24")
    page.title = t("SafeFlight - sesión ocupada")
    page.theme_mode = ft.ThemeMode.DARK
    page.bgcolor = "#111111"
    page.vertical_alignment = ft.MainAxisAlignment.CENTER
    page.horizontal_alignment = ft.CrossAxisAlignment.CENTER
    page.add(
        ft.Column(
            [
                ft.Text(
                    t("SafeFlight ya está abierto en otra pestaña o equipo"),
                    size=22,
                    weight=ft.FontWeight.BOLD,
                ),
                ft.Text(
                    t(
                        "Solo se permite una sesión a la vez: el enlace con el vehículo y el vídeo son únicos.\nCierra o recarga la otra pestaña y pulsa Reintentar."
                    )
                ),
                ft.Button(t("Reintentar"), on_click=retry),
                status,
            ],
            horizontal_alignment=ft.CrossAxisAlignment.CENTER,
            spacing=16,
        )
    )
    page.update()


def main(page: ft.Page):
    if not _ui_session.acquire(page):
        print("[WEB] Sesión rechazada: ya hay otra pestaña activa.")
        _show_session_busy(page)
        return
    SafeFlightApp(page)


def run_self_check() -> int:
    """Non-interactive check used by build.py and CI on packaged builds.

    Verifies that the bundled resources, the native video stack and the
    profile store work on this platform without opening the GUI and
    without opening any network connection.
    """
    import platform
    import tempfile

    report = {
        "app": "SafeFlight",
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "machine": platform.machine(),
        "frozen": bool(getattr(sys, "frozen", False)),
        "checks": {},
    }
    ok = True

    def check(name, func):
        nonlocal ok
        try:
            report["checks"][name] = {"ok": True, "detail": func()}
        except Exception as exc:  # report every failure, do not stop early
            ok = False
            report["checks"][name] = {"ok": False, "detail": f"{type(exc).__name__}: {exc}"}

    res = resource_dir()

    def require_file(path):
        if not path.is_file():
            raise FileNotFoundError(str(path))
        return str(path)

    def native_video():
        from importlib.metadata import version

        import flet_video  # noqa: F401  (Python side; libmpv ships inside the Flet client)

        return t(
            "flet-video {version} (RTSP con libmpv en el cliente Flet)",
            version=version("flet-video"),
        )

    check("assets", lambda: require_file(res / "assets" / "drone_icon.png"))
    check("native_video", native_video)

    def mavlink_dialects():
        import importlib

        for name in (
            "pymavlink.dialects.v10.ardupilotmega",
            "pymavlink.dialects.v20.ardupilotmega",
        ):
            importlib.import_module(name)
        return "MAVLink 1 and MAVLink 2 ardupilotmega dialects available"

    check("mavlink_dialects", mavlink_dialects)
    check("flet", lambda: ft.__version__ if hasattr(ft, "__version__") else "imported")

    def profiles_roundtrip():
        with tempfile.TemporaryDirectory() as tmp:
            store = ProfileStore(config_dir=Path(tmp), environ={}).load()
            store.save()
            again = ProfileStore(config_dir=Path(tmp), environ={}).load()
            return [p.id for p in again.profiles]

    check("profile_store", profiles_roundtrip)
    check("user_config_dir", lambda: str(user_config_dir()))
    check(
        "i18n",
        lambda: f"{i18n.language()} · en {len(i18n.catalog('en'))} texts",
    )

    report["ok"] = ok
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if "--self-check-output" in sys.argv:
        index = sys.argv.index("--self-check-output") + 1
        if index < len(sys.argv):
            with open(sys.argv[index], "w", encoding="utf-8") as handle:
                handle.write(text + "\n")
    print(text)
    return 0 if ok else 1


def run():
    """Command-line entry point: ``safeflight`` / ``python -m safeflight`` [--fleet | --self-check]."""
    if "--self-check" in sys.argv:
        sys.exit(run_self_check())
    start_session_log()
    ft.context.disable_auto_update()
    # Both views: no Flet window may outlive a crashed backend (stale control display).
    from safeflight.config.native_lifetime import bind_frontend_lifetime

    bind_frontend_lifetime()
    if "--fleet" in sys.argv:
        from safeflight.ui.fleet_app import main as fleet_main

        ft.run(fleet_main)
    else:
        ft.run(main)


if __name__ == "__main__":
    run()
