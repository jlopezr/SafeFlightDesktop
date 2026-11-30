# SafeFlight Desktop v0.2.0 RC - video RTP/RTSP
import os
import sys
import json
import math
import time
import base64
import av
import asyncio
import threading
import traceback
import collections
import collections.abc
from urllib.parse import urlsplit
from io import BytesIO
from dataclasses import dataclass
from typing import List, Optional, Tuple

if not hasattr(collections, "MutableMapping"):
    collections.MutableMapping = collections.abc.MutableMapping

import flet as ft
import flet_map as fmap
import flet_charts as fch
from PIL import Image, ImageDraw, ImageFont

from dronekit import VehicleMode

from models.DroneManager import DroneManager
from models import CommandGuard as cg
from models.Trajectory import Trajectory
from models.AppPaths import resource_dir, user_config_dir
from models.MapView import MapFollower, MapViewStore, vehicle_position
from models import MissionPlan as mplan
from models import SitlResult as sitl
from models import SitlTrust as sitl_trust
from models import VideoStatus as vstatus
from models import ArProjection as arp
from models.AppLogging import active_log_path, start_session_log
from models.SingleSession import SingleSession
from models.ConnectionProfiles import (
    ConnectionProfile,
    ProfileStore,
    redact_url,
    write_runtime_sdp,
)
from ui.ConnectionProfilesPanel import ConnectionProfilesPanel
import argparse


_g_drone_manager = None
_g_frame_lock = threading.Lock()
_g_latest_frame = None
_g_video_thread_running = False
_g_video_thread = None
_g_video_frame_times = collections.deque(maxlen=120)
_g_video_last_frame_at = None
# Video source shared by the receiver thread. Changing the generation makes
# the receiver drop the current stream and open the new source.
_g_stream_sdp = None
_g_stream_generation = 0
_g_rtsp_transport = "tcp"
_g_video_reconnect_s = 1.0
# What the receiver actually observes (attempts, stream, frames, errors).
_g_video_status = vstatus.VideoStatusTracker()


def _set_global_video_source(source, rtsp_transport="tcp", reconnect_s=1.0):
    """Publish a new video source (SDP path, RTSP URL or None)."""
    global _g_stream_sdp, _g_stream_generation, _g_rtsp_transport, _g_video_reconnect_s
    global _g_latest_frame, _g_video_last_frame_at
    with _g_frame_lock:
        _g_stream_sdp = source
        _g_rtsp_transport = rtsp_transport if rtsp_transport in ("tcp", "udp") else "tcp"
        _g_video_reconnect_s = max(0.2, float(reconnect_s))
        _g_stream_generation += 1
        is_rtsp = bool(source) and str(source).startswith(("rtsp://", "rtsps://"))
        protocol = None if not source else (f"RTSP/{_g_rtsp_transport.upper()}" if is_rtsp else "RTP/UDP")
        _g_video_status.set_source(_g_stream_generation, protocol,
                                   redact_url(source) if is_rtsp else source)
        _g_latest_frame = None
        _g_video_last_frame_at = None
        _g_video_frame_times.clear()


def _global_video_worker():
    global _g_latest_frame, _g_video_thread_running
    global _g_stream_sdp, _g_video_last_frame_at

    print("[GLOBAL VIDEO] Iniciando receptor PyAV...", flush=True)

    options = {
        "protocol_whitelist": "file,crypto,data,udp,rtp,tcp",
    }

    while _g_video_thread_running:
        with _g_frame_lock:
            source = _g_stream_sdp
            generation = _g_stream_generation
            rtsp_transport = _g_rtsp_transport
            reconnect_s = _g_video_reconnect_s
        if not source:
            time.sleep(0.5)
            continue

        try:
            is_rtsp = source.startswith(("rtsp://", "rtsps://"))
            source_type = f"RTSP/{rtsp_transport.upper()}" if is_rtsp else "RTP/UDP"
            print(
                f"[GLOBAL VIDEO] Esperando señal {source_type} "
                f"({redact_url(source) if is_rtsp else source})...",
                flush=True,
            )
            source_options = {"rtsp_transport": rtsp_transport} if is_rtsp else options
            _g_video_status.attempt_started(generation)

            with av.open(
                source,
                mode="r",
                format="rtsp" if is_rtsp else "sdp",
                options=source_options,
                timeout=(5.0, 5.0),
            ) as container:

                first_frame_received = False
                try:
                    _stream = container.streams.video[0]
                    _g_video_status.stream_opened(
                        generation, _stream.codec_context.name, container.metadata.get("title"))
                except Exception:
                    _g_video_status.stream_opened(generation, None, None)

                for decoded_frame in container.decode(video=0):
                    if not _g_video_thread_running:
                        break
                    if generation != _g_stream_generation:
                        print("[GLOBAL VIDEO] Fuente cambiada; reabriendo.", flush=True)
                        break

                    frame = decoded_frame.to_ndarray(format="rgb24")
                    received_at = time.monotonic()

                    with _g_frame_lock:
                        if generation != _g_stream_generation:
                            break
                        _g_latest_frame = frame
                        _g_video_last_frame_at = received_at
                        _g_video_frame_times.append(received_at)
                    _g_video_status.frame(generation, frame.shape[1], frame.shape[0], received_at)

                    if not first_frame_received:
                        print(
                            "[GLOBAL VIDEO] Señal recibida: "
                            f"{frame.shape[1]}x{frame.shape[0]}",
                            flush=True,
                        )
                        first_frame_received = True

                if _g_video_thread_running and generation == _g_stream_generation:
                    _g_video_status.stream_ended(generation)
                    print(
                        "[GLOBAL VIDEO] Flujo interrumpido.",
                        flush=True,
                    )

        except Exception as exc:
            _g_video_status.attempt_failed(generation, exc)
            if _g_video_thread_running:
                print(
                    "[GLOBAL VIDEO] Sin señal o error: "
                    f"{type(exc).__name__}: {exc}",
                    flush=True,
                )

        if _g_video_thread_running and generation == _g_stream_generation:
            time.sleep(reconnect_s)

    print("[GLOBAL VIDEO] Receptor detenido.", flush=True)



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
        if not hasattr(VehicleMode, "fixed_mode_map"):
            VehicleMode.fixed_mode_map = standard_modes
        else:
            VehicleMode.fixed_mode_map.update(standard_modes)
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


_overlay_fonts = {}

# Web mode serves one Page per browser tab, but the vehicle link and video are global:
# only one tab may own the UI (see models/SingleSession.py).
_ui_session = SingleSession()


def _overlay_font(size: int):
    """Pillow's bundled scalable font, cached per pixel size (video overlay text)."""
    font = _overlay_fonts.get(size)
    if font is None:
        font = _overlay_fonts[size] = ImageFont.load_default(size=size)
    return font


def _ellipse_box(x, y, rx, ry):
    return (x - rx, y - ry, x + rx, y + ry)


@dataclass
class SimplePoint:
    x: float
    y: float
    z: float
    name: Optional[str] = None


class SafeFlightApp:
    def __init__(self, page: ft.Page):
        self.page = page
        self.page.title = "SafeFlight Desktop"
        self.page.theme_mode = ft.ThemeMode.DARK
        self.page.padding = 0
        self.page.spacing = 0
        self.page.window_width = 1366
        self.page.window_height = 768
        self.page.window_min_width = 1100
        self.page.window_min_height = 650
        self.page.bgcolor = "#111111"
        self.page.on_close = self._on_page_close
        self.page.on_disconnect = self._on_page_disconnect
        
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

        # La configuración pertenece al usuario, no al ejecutable:
        # %APPDATA% (Windows), ~/Library/Application Support (macOS)
        # o ~/.config (Linux). Ver models/AppPaths.py.
        self.video_config_dir = str(user_config_dir())

        # Perfiles de conexión (SIYI / 5G-VPN / SITL / personalizados).
        self.profile_store = ProfileStore().load()
        for warning in self.profile_store.warnings:
            print(f"[PROFILES] {warning}")
        self.active_profile = self.profile_store.active
        self.connected_profile_id = None
        self.stream_sdp = self._stream_source_for(self.active_profile)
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
        self.drone_manager = _g_drone_manager
        self.is_updating = False
        self.drone_marker = None
        self.drone_path_layer = None
        self.flight_start_time = None
        self.path_points: List[Tuple[float, float]] = []
        self.last_heading = -1
        self.altitude_history: List[float] = []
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

        self.placeholder_image_bytes = self._build_placeholder_image_bytes()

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

        # vídeo
        self.video_thread_running = False  # No arranca hasta _start_background_services
        self.video_thread = None
        self.video_display_size = (1280, 720)
        self.latest_encoded_frame = None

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
            label="Altura relativa (m)",
            autofocus=True,
            keyboard_type=ft.KeyboardType.NUMBER,
            bgcolor="#1b1b1b",
            color="white",
        )

        self.wp_popup = ft.Container(
            visible=False,
            expand=True,
            bgcolor="#00000099",
            alignment=ft.Alignment(0,0),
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
                        ft.Text("Introduce la altura relativa del waypoint.", color="white"),
                        self.wp_alt_field,
                        ft.Row(
                            alignment=ft.MainAxisAlignment.END,
                            controls=[
                                ft.TextButton("Cancelar", on_click=self._cancel_wp_alt_dialog),
                                ft.Button("Aceptar", on_click=self._confirm_wp_alt_dialog),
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
            await self.map_widget.center_on(point=fmap.MapLatitudeLongitude(view.lat, view.lon), zoom=view.zoom)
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
            self._update_map_source_text("Seguimiento desactivado al mover el mapa")
            self._safe_page_update()

    def _update_map_source_text(self, extra=None):
        if self.map_follower.last_position is not None:
            source = "posición del dron (GPS 3D)"
        elif self.map_view_store.saved is not None:
            source = "vista inicial guardada"
        else:
            source = "vista mundial (sin GPS válido del dron)"
        self.map_source_text.value = f"Mapa: {source}" + (f" · {extra}" if extra else "")

    async def _on_follow_drone_change(self, e):
        view = self.map_follower.set_follow(bool(self.follow_drone_switch.value))
        if self.follow_drone_switch.value and view is None:
            self._update_map_source_text("se centrará con el primer GPS 3D válido")
        else:
            self._update_map_source_text()
        if view is not None:
            await self._move_map_to(view)
        self._safe_page_update()

    async def _save_map_view(self, e=None):
        try:
            camera = await self.map_widget.get_camera()
            view = self.map_view_store.save_view(camera.center.latitude, camera.center.longitude, camera.zoom)
        except Exception as exc:
            self._show_message(f"No se pudo guardar la vista del mapa: {exc}", error=True)
            return
        print(f"[MAPA] Vista inicial guardada: {view.lat:.6f}, {view.lon:.6f} · zoom {view.zoom:.1f}", flush=True)
        self._update_map_source_text()
        self._show_message("Vista guardada como ubicación inicial del mapa.")

    def _clear_map_view(self, e=None):
        self.map_view_store.clear()
        self._update_map_source_text()
        self._show_message("Vista inicial eliminada: el mapa abrirá en la vista mundial sin GPS del dron.")
        
        
    def _on_page_disconnect(self, e):
        self._on_closing("disconnect")

    def _on_page_close(self, e):
        self._on_closing("close")
        
    def _normalize_key(self, key: str) -> str:
        return (key or "").strip().lower()

    def _text_input_has_focus(self) -> bool:
        return (
            getattr(self.conn_entry, "focused", False)
            or getattr(self.wp_alt_field, "focused", False)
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
            label="Perfil de conexión",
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
            border_radius=10,
            bgcolor="#1b1b1b",
            color="white",
        )
        self.btn_edit_profiles = ft.TextButton(
            "Editar perfiles…",
            on_click=self._open_profiles_panel,
            disabled=bool(self.page.web),
        )
        self.link_status_text = ft.Text(
            "MAVLink: sin conexión", size=12, color="#aaaaaa"
        )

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

        self.btn_connect = ft.Button(
            "CONNECT",
            bgcolor="#28a745",
            color="white",
            on_click=self._connect_action,
            style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=10)),
        )

        # Keyboard control sends velocity setpoints: only selectable during an
        # authorised control session (CommandGuard also blocks it at the link).
        self.radio_keyboard = ft.Radio(value=DroneManager.CONTROL_KEYBOARD, label="Keyboard", disabled=True)
        self.controlmode_radio = ft.RadioGroup(
            value=DroneManager.CONTROL_TRAJECTORY,
            on_change=self.on_control_mode_change,
            content=ft.Column(
                spacing=2,
                controls=[
                    self.radio_keyboard,
                    ft.Radio(value=DroneManager.CONTROL_TRAJECTORY, label="Trajectory"),
                ],
            ),
        )

        
        self.btn_takeoff = ft.Button(
            "TAKEOFF",
            disabled=True,
            height=40,
            on_click=self._takeoff_action,
            style=ft.ButtonStyle(shape=ft.RoundedRectangleBorder(radius=10)),
            bgcolor = "#3b8ed0",
            color = "white",
        )

        self.btn_land = ft.Button(
            "LAND",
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
            "SOLO MONITORIZACIÓN · comandos bloqueados", size=12, color="#f0b429",
            weight=ft.FontWeight.BOLD,
        )
        self.btn_authorize = ft.TextButton("Autorizar control…", on_click=self._open_authorize_dialog, disabled=True)
        self.btn_revoke = ft.TextButton("Revocar", on_click=self._revoke_session, disabled=True)

        self.traj_switch = ft.Switch(
            label="Create trajectory",
            value=False,
            on_change=self._on_traj_switch_change,
        )
        self.radio_button_constant = ft.Radio(value="constant", label="Constant altitude TO", autofocus=False)
        self.radio_button_variable = ft.Radio(value="variable", label="Variable altitude", autofocus=False)
        self.alt_mode_radio = ft.RadioGroup(
            value="constant",
            on_change=self._on_altitude_mode_change,
            content=ft.Column(
                spacing=2,
                controls=[
                    self.radio_button_constant, self.radio_button_variable
                ],
            ),
        )

        self.btn_save_traj = ft.Button(
            "Save trajectory",
            bgcolor="#3b8ed0",
            color="white",
            on_click=self._save_trajectory_to_file,
        )
        self.btn_load_traj = ft.Button(
            "Import trajectory",
            on_click=self._load_trajectory_from_file,
        )
        self.btn_clear_traj = ft.Button(
            "Clear Trajectory",
            bgcolor="#e74c3c",
            color="white",
            on_click=self._clear_trajectory,
            
        )

        self.mission_plan = None
        self.btn_import_plan = ft.Button(
            "Importar .plan",
            icon=ft.Icons.MAP_OUTLINED,
            on_click=self._import_mission_plan,
        )
        self.btn_clear_plan = ft.TextButton(
            "Quitar misión",
            on_click=self._clear_mission_plan,
            disabled=True,
        )
        self.mission_status_text = ft.Text("Sin misión cargada", color="#aaaaaa", size=12,
                                           weight=ft.FontWeight.BOLD)
        self.mission_summary_text = ft.Text("", color="#dddddd", size=11, visible=False)
        self.mission_issues_text = ft.Text("", color="#cbd5e1", size=10, selectable=True, visible=False)
        self.mission_result = None
        self.btn_import_result = ft.TextButton(
            "Importar resultado SITL",
            icon=ft.Icons.FACT_CHECK_OUTLINED,
            on_click=self._import_sitl_result,
            disabled=True,
        )
        self.mission_result_title = ft.Text("", size=11, weight=ft.FontWeight.BOLD, visible=False)
        self.mission_result_text = ft.Text("", color="#cbd5e1", size=10, selectable=True, visible=False)

        self.follow_drone_switch = ft.Switch(
            label="Seguir dron",
            value=True,
            on_change=self._on_follow_drone_change,
        )
        self.btn_save_map_view = ft.TextButton(
            "Guardar esta vista como ubicación inicial",
            on_click=self._save_map_view,
        )
        self.btn_clear_map_view = ft.TextButton(
            "Olvidar vista guardada",
            on_click=self._clear_map_view,
        )
        self.map_source_text = ft.Text("", color="#aaaaaa", size=11)
        self._update_map_source_text()

        self.ar_info_text = ft.Text(self._ar_info(), color="#aaaaaa", size=10)
        self.vr_switch = ft.Switch(
            label="Realidad aumentada (AR)",
            value=False,
            on_change=self._on_vr_switch_change,
        )

        self.video_port_info_text = ft.Text(
            f"Fuente en uso: {self.active_profile.video_summary()}",
            color="#aaaaaa",
            size=11,
        )
        self.video_state_text = ft.Text("● Conectando", color="#facc15", size=13, weight=ft.FontWeight.BOLD)
        self.video_summary_text = ft.Text("—", color="#dddddd", size=12)
        self.video_origin_text = ft.Text("Origen desconocido (sin flujo)", color="#aaaaaa", size=11)
        self.video_reason_text = ft.Text("", color="#fb923c", size=11, visible=False)
        self.video_diag_text = ft.Text("", color="#9ca3af", size=10, selectable=True, visible=False)
        self.btn_video_diag = ft.TextButton("Diagnóstico", on_click=self._toggle_video_diagnostics)
        self.video_panel = ft.Column(
            spacing=3,
            controls=[
                self.video_state_text,
                self.video_summary_text,
                self.video_origin_text,
                self.video_reason_text,
                self.video_port_info_text,
                ft.Text("Se cambia en el perfil (Editar perfiles…).", color="#777777", size=10),
                self.btn_video_diag,
                self.video_diag_text,
            ],
        )
        log_path = active_log_path()
        self.log_path_text = ft.Text(
            f"Log: {log_path}" if log_path else "Log: solo consola",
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
                    self.conn_entry,
                    self.btn_edit_profiles,
                    self.btn_connect,
                    self.link_status_text,
                    ft.Divider(color="#333333"),
                    ft.Text(
                        "MISSION SETTINGS",
                        size=12,
                        weight=ft.FontWeight.BOLD,
                        color="gray",
                    ),
                    ft.Text("Speed:", size=13),
                    self.speed_slider,
                    self.speed_value_text,
                    ft.Text("Takeoff altitude(m):", size=13),
                    self.alt_slider,
                    self.alt_value_text,
                    ft.Divider(color="#333333"),
                    ft.Text(
                        "COMMANDMENTS",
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
                        "TRAJECTORY COMMANDS",
                        size=12,
                        weight=ft.FontWeight.BOLD,
                        color="gray",
                    ),
                    self.traj_switch,
                    ft.Text("Trajectory height:", size=13),
                    self.alt_mode_radio,
                    self.btn_save_traj,
                    self.btn_load_traj,
                    self.btn_clear_traj,
                    ft.Divider(color="#333333"),
                    ft.Text(
                        "MISIÓN (.plan)",
                        size=12,
                        weight=ft.FontWeight.BOLD,
                        color="gray",
                    ),
                    ft.Text("Solo visualización y validación: no se envía nada al vehículo.",
                            color="#777777", size=10),
                    ft.Row([self.btn_import_plan, self.btn_clear_plan], spacing=4, wrap=True),
                    self.mission_status_text,
                    self.mission_summary_text,
                    self.mission_issues_text,
                    self.btn_import_result,
                    self.mission_result_title,
                    self.mission_result_text,
                    ft.Divider(color="#333333"),
                    ft.Text(
                        "MAPA",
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
                        "APP SETTINGS",
                        size=12,
                        weight=ft.FontWeight.BOLD,
                        color="gray",
                    ),
                    self.vr_switch,
                    self.ar_info_text,
                    ft.Divider(color="#333333"),
                    ft.Text(
                        "VÍDEO",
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
        # VIDEO
        self.video_view = ft.Image(
            src=self.placeholder_image_bytes,
            fit="cover",
            gapless_playback=True,
            expand=True,
            width = float("inf"),
        )

        # Indicador independiente del fotograma: mantiene su tamaño en
        # la vista previa pequeña y en la vista principal.
        self.video_status_text = ft.Text(
            "● CONECTANDO",
            color="#facc15",
            size=11,
            weight=ft.FontWeight.BOLD,
            no_wrap=True,
        )
        self.video_metrics_text = ft.Text(
            "RX -- FPS  |  AGE -- ms",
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

        self.video_container_big = ft.Container(
            bgcolor="black",
            border_radius=12,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            content=ft.Stack(
                expand=True,
                controls=[
                    self.video_view,
                    self.video_status_overlay,
                ],
            ),
            expand=True,
        )

        # MAPA LEAFLET
        self.tile_layer = fmap.TileLayer(
            #url_template="https://mt0.google.com/vt/lyrs=s&hl=en&x={x}&y={y}&z={z}",
            url_template="https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
            #url_template="https://tile.openstreetmap.org/{z}/{x}/{y}.png",
            user_agent_package_name="safeflight_app",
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
            initial_center=fmap.MapLatitudeLongitude(self.map_current_view[0], self.map_current_view[1]),
            initial_zoom=self.map_current_view[2],
            interaction_configuration=fmap.InteractionConfiguration(
                flags=fmap.InteractionFlag.ALL,
                keyboard_configuration=fmap.KeyboardConfiguration(autofocus=False, enable_arrow_keys_panning=False, enable_wasd_panning=False),
            ),
            on_tap=self._map_left_click_add_point,
            on_position_change=self._on_map_position_change,
            #on_event=self._map_event_fallback,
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

        self.mini_preview_container = ft.Container(
            width=320,
            height=190,
            right=16,
            bottom=70,
            border_radius=12,
            clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
            border= ft.Border.all(),
        )

        self.btn_swap = ft.IconButton(
            tooltip="Intercambiar mapa y vídeo",
            icon = ft.Icons.REPEAT_ROUNDED,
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
            tooltip="Mostrar u ocultar controles",
            icon = ft.Icons.MENU_ROUNDED,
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
            tooltip="Mostrar u ocultar telemetría",
            icon = ft.Icons.BAR_CHART_ROUNDED,
            width=50,
            height=50,
            style=ft.ButtonStyle(
                bgcolor="#1e1e2e",
                color="white",
                shape=ft.RoundedRectangleBorder(radius=10),
            ),
            on_click=self._toggle_telemetry,
        )

        self.lbl_arm = ft.Text(
            "⬤", color="#e74c3c", size=12, weight=ft.FontWeight.BOLD
        )
        self.lbl_mode = ft.Text("MODE: ---", color="#aaaaaa", size=12, weight=ft.FontWeight.BOLD)
        self.lbl_alt_hud = ft.Text("H: 0.0m", color="#aaaaaa", size=12, weight=ft.FontWeight.BOLD)
        self.lbl_dist_hud = ft.Text("D: 0m", color="#aaaaaa", size=12, weight=ft.FontWeight.BOLD)
        self.lbl_speed = ft.Text("SPD: 0.0m/s", color="#aaaaaa", size=12, weight=ft.FontWeight.BOLD)
        self.lbl_batt = ft.Text("BAT: ---%", color="#aaaaaa", size=12, weight=ft.FontWeight.BOLD)
        self.lbl_time = ft.Text("T: 00:00", color="#aaaaaa", size=12, weight=ft.FontWeight.BOLD)
        self.lbl_sats = ft.Text("SAT: 0", color="#aaaaaa", size=12, weight=ft.FontWeight.BOLD)

        
        def sep():
            return ft.Text("|", color="#444444", size=12)

        self.hud_bar =ft.Column(
            horizontal_alignment=ft.MainAxisAlignment.CENTER,
            controls=[
                ft.Container(
                    alignment=ft.Alignment(0,0.8),
                    bgcolor="#1e1e2e",
                    border_radius=12,
                    padding=ft.Padding.symmetric(horizontal=12, vertical=8),
                    width=475,
                    content=ft.Row(
                        spacing=8,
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
                            #sep(),
                            #self.lbl_batt,
                            sep(),
                            self.lbl_time,
                            sep(),
                            self.lbl_sats,
                        ],
                    ),
                )
            ]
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
                    self.mini_preview_container,
                    ft.Container(top=12, right=12, content=self.btn_swap),
                    ft.Container(bottom=10, left=10, content=self.btn_toggle_sidebar),
                    ft.Container(bottom = 20, left = 350, alignment = ft.Alignment(0,0.8), content=self.hud_bar),
                    ft.Container(bottom=10, right=10, content=self.btn_toggle_telemetry),
                    self.wp_popup,
                ],
            ),
        )

        self._arrange_views()

    def _build_telemetry_area(self):
        self.lbl_status = ft.Text(
            "DISARMED",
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
            autofocus = True,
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
            on_update=self._safe_page_update,
        )

        self.root = ft.Stack(
            expand=True,
            controls=[
                self.root_content,   # ← solo esto, sin el kb_listener aquí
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

        global _g_video_thread_running, _g_video_thread
        _set_global_video_source(
            self.stream_sdp,
            self.active_profile.video.rtsp_transport,
            self.active_profile.timeouts.video_reconnect_interval_s,
        )
        if not _g_video_thread_running:
            _g_video_thread_running = True
            _g_video_thread = threading.Thread(target=_global_video_worker, daemon=True)
            _g_video_thread.start()

        self._kb_thread = threading.Thread(
            target=self._kb_control_worker,
            name=f"kb-worker-{self.session_id}",
            daemon=True,
        )
        self._kb_thread.start()

        self.video_task = self._safe_run_task(self._update_video_display_loop)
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
        self.big_stack_content.controls.clear()

        if self.is_video_main:
            print("VISTA PRINCIPAL: VIDEO | MAPA EN PREVIEW")
            self.video_container_big.expand = True
            self.video_container_big.width = None
            self.video_container_big.height = None
            
            # Mapa → mini: tamaño fijo
            self.map_container_big.expand = False
            self.map_container_big.width = 320
            self.map_container_big.height = 190
            self.big_stack_content.controls.append(self.video_container_big)
            self.mini_preview_container.content = self.map_container_big
        else:
            print("VISTA PRINCIPAL: MAPA | VIDEO EN PREVIEW")
            self.map_container_big.expand = True
            self.map_container_big.width = None
            self.map_container_big.height = None
            
            # Video → mini: tamaño fijo
            self.video_container_big.expand = False
            self.video_container_big.width = 320
            self.video_container_big.height = 190
            self.big_stack_content.controls.append(self.map_container_big)
            self.mini_preview_container.content = self.video_container_big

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
        text = f"Mostrar Home y puntos de misión sobre el vídeo. {cam.describe()}."
        if not cam.calibrated:
            text += " Posiciones APROXIMADAS (distancias con «~»)."
        elif not cam.stabilized:
            text += " Aproximadas también si falta la actitud del dron o hay alabeo > 5°."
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

    def _draw_ar_banner(self, draw, width, has_pose, attitude=None):
        """Top-right AR status label. ``draw`` is an ImageDraw over an RGB frame."""
        reason = arp.accuracy(self.ar_camera, attitude)
        if not has_pose:
            label, color = "AR: SIN POSICION GPS VALIDA", (255, 0, 0)
        elif reason == "cámara sin calibrar":
            label, color = "AR APROXIMADA: CAMARA SIN CALIBRAR", (255, 200, 0)
        elif reason:
            label, color = "AR APROXIMADA: ORIENTACION DE CAMARA NO FIABLE", (255, 200, 0)
        else:
            label, color = "AR", (0, 255, 0)
        font = _overlay_font(14)
        left, top, right, bottom = draw.textbbox((0, 0), label, font=font, anchor="ls")
        tw, th = right - left, bottom - top
        x0 = width - tw - 16
        draw.rectangle((x0 - 6, 8, x0 + tw + 6, 8 + th + 12), fill=(0, 0, 0))
        draw.text((x0, 8 + th + 5), label, fill=color, font=font, anchor="ls")

    # ========================================================
    # CONNECTION PROFILES / VIDEO SOURCE
    # ========================================================
    def _profile_options(self):
        return [
            ft.DropdownOption(key=p.id, text=p.name)
            for p in self.profile_store.profiles
        ]

    def _stream_source_for(self, profile: ConnectionProfile):
        """Devuelve la fuente para PyAV: URL RTSP, ruta SDP o None."""
        video = profile.video
        if video.mode == "rtsp":
            return video.rtsp_url
        if video.mode == "none":
            return None
        try:
            return str(write_runtime_sdp(self.video_config_dir, video.rtp_udp_port))
        except (OSError, ValueError) as exc:
            # No se intenta modificar el stream.sdp empaquetado.
            print(f"[VIDEO CONFIG] No se pudo crear el SDP de usuario: {exc}")
            return os.path.join(self.base_dir, "stream.sdp")

    def _apply_video_source(self, profile: ConnectionProfile):
        self.stream_sdp = self._stream_source_for(profile)
        _set_global_video_source(
            self.stream_sdp,
            profile.video.rtsp_transport,
            profile.timeouts.video_reconnect_interval_s,
        )
        self.video_port_info_text.value = (
            f"Fuente en uso: {profile.video_summary()}"
        )
        print(f"[VIDEO CONFIG] Fuente aplicada: {profile.video_summary()}")

    def _mavlink_session_active(self) -> bool:
        dm = self.drone_manager
        return bool(dm and dm.link and dm.link.is_connected)

    def _activate_profile(self, profile: ConnectionProfile):
        """Aplica el perfil: vídeo inmediato; MAVLink en la próxima conexión."""
        self.active_profile = profile
        self.profile_dropdown.options = self._profile_options()
        self.profile_dropdown.value = profile.id
        self.conn_entry.value = profile.mavlink_connection_string()
        self._apply_video_source(profile)
        if (
            self._mavlink_session_active()
            and self.connected_profile_id is not None
            and self.connected_profile_id != profile.id
        ):
            self._show_message(
                "Vídeo actualizado. La sesión MAVLink actual se mantiene; "
                "el nuevo endpoint se usará al reiniciar SafeFlight.",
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
            self._show_message(f"No se pudo seleccionar el perfil: {exc}", error=True)
            return
        self._activate_profile(profile)

    def _open_profiles_panel(self, e=None):
        if self.closing:
            return
        self._clear_keyboard_state()
        self.profiles_panel.open(self.active_profile.id)

    def _on_profile_saved(self, profile: ConnectionProfile):
        self._activate_profile(self.profile_store.active)
        self._show_message(f"Perfil '{profile.name}' guardado y seleccionado.")

    def _update_link_status(self, vehicle):
        """Muestra el tiempo desde el último HEARTBEAT recibido."""
        try:
            age = vehicle.last_heartbeat if vehicle is not None else None
        except Exception:
            age = None
        stale_after = self.active_profile.timeouts.telemetry_stale_s
        if age is None:
            text, color = "MAVLink: sin heartbeat", "#aaaaaa"
        elif age <= stale_after:
            text, color = f"MAVLink: OK · último heartbeat {age:.1f} s", "#4ade80"
        else:
            text, color = f"MAVLink: TELEMETRÍA OBSOLETA · {age:.1f} s", "#fb7185"
        if self.link_status_text.value != text:
            self.link_status_text.value = text
            self.link_status_text.color = color

    # ========================================================
    # VIDEO
    # ========================================================
    def _refresh_video_status(self, force=False):
        """Overlay and VÍDEO panel from what the receiver observed (max. 2 updates/s)."""
        now = time.monotonic()
        if not force and now - self._video_status_last_update < 0.5:
            return
        self._video_status_last_update = now
        snap = _g_video_status.snapshot(stale_s=self.active_profile.timeouts.video_stale_s)

        self.video_status_text.value = f"● {snap.label.upper()}"
        self.video_status_text.color = snap.color
        if snap.state == vstatus.LIVE:
            age = "--" if snap.age_ms is None else f"{snap.age_ms:.0f}"
            metrics = f"RX {snap.fps:.1f} FPS  |  AGE {age} ms"
        else:
            metrics = "RX 0.0 FPS  |  AGE -- ms"
        if snap.resolution:
            metrics += f"  |  {snap.resolution}"
        self.video_metrics_text.value = metrics

        self.video_state_text.value = f"● {snap.label}"
        self.video_state_text.color = snap.color
        self.video_summary_text.value = snap.summary()
        self.video_origin_text.value = snap.origin_text
        self.video_reason_text.value = f"Motivo: {snap.reason}" if snap.reason else ""
        self.video_reason_text.visible = bool(snap.reason)
        self.video_diag_text.value = "\n".join([
            f"Fuente: {snap.source or '—'}",
            f"Protocolo: {snap.protocol} · códec: {snap.codec or '—'}",
            f"Título del flujo: {snap.title or '—'}",
            f"Fotogramas recibidos: {snap.frames} · intentos de conexión: {snap.attempts}",
            f"Antigüedad máx. para 'En directo': {self.active_profile.timeouts.video_stale_s:.1f} s",
            f"Último error: {snap.last_error or '—'}",
        ])
        self._safe_control_update(self.video_status_overlay, "video_status_overlay.update")
        self._safe_control_update(self.video_panel, "video_panel.update")

    def _toggle_video_diagnostics(self, e=None):
        self.video_diag_text.visible = not self.video_diag_text.visible
        self.btn_video_diag.content = "Ocultar diagnóstico" if self.video_diag_text.visible else "Diagnóstico"
        self._refresh_video_status(force=True)

    #async def _update_video_display_loop(self):
    #    while not self.closing:
    async def _update_video_display_loop(self):
        last_frame_time = None
        black_visible = False

        while not self.closing:
            try:
                frame = None
                frame_received_at = None
                rx_times = ()

                global _g_frame_lock, _g_latest_frame

                with _g_frame_lock:
                    if _g_latest_frame is not None:
                        frame = _g_latest_frame.copy()
                        frame_received_at = _g_video_last_frame_at
                        _g_latest_frame = None

                    rx_times = tuple(_g_video_frame_times) 

                now = time.monotonic()
                self._refresh_video_status()

                if frame is not None:
                    last_frame_time = now
                    black_visible = False

                elif last_frame_time is not None and now - last_frame_time < 1.5:
                    await asyncio.sleep(0.05)
                    continue

                elif black_visible:
                    await asyncio.sleep(0.2)
                    continue

                if frame is not None:
                    target_w, target_h = self.video_display_size
                    pil_img = Image.fromarray(frame).resize((target_w, target_h), Image.BILINEAR)
                    draw = ImageDraw.Draw(pil_img)

                    try:
                        if self.drone_manager.link and self.drone_manager.link.vehicle:
                            vehicle = self.drone_manager.link.vehicle

                            # AR: HOME (pinhole projection, models/ArProjection.py)
                            ar_pose = self._ar_pose(vehicle) if self.vr_enabled else None
                            ar_att = self._ar_attitude(vehicle) if self.vr_enabled else None
                            if self.vr_enabled:
                                self._draw_ar_banner(draw, target_w, ar_pose is not None, ar_att)
                            home = self.drone_manager.home_location
                            # Relative frame: HOME is altitude 0 (same reference as the vehicle and waypoints).
                            home_data = (
                                arp.project(*ar_pose, home.lat, home.lon, 0.0, target_w, target_h,
                                            self.ar_camera, ar_att)
                                if ar_pose and home else None
                            )
                            if home_data:
                                x, y = home_data.x, home_data.y
                                radius_x, radius_y = arp.marker_radii(home_data, 700, 15, 200, 3)

                                draw.ellipse(
                                    _ellipse_box(x, y, radius_x, radius_y),
                                    fill=(220, 220, 220),
                                    outline=(0, 0, 0),
                                    width=1,
                                )
                                draw.text(
                                    (x - 7, y - radius_y - 12),
                                    "H",
                                    fill=(0, 0, 0),
                                    font=_overlay_font(14),
                                    anchor="ls",
                                    stroke_width=1,
                                    stroke_fill=(0, 0, 0),
                                )
                                draw.text(
                                    (x - 10, y + 30),
                                    arp.distance_label(home_data),
                                    fill=(255, 255, 255),
                                    font=_overlay_font(14),
                                    anchor="ls",
                                )

                            # WAYPOINTS VR
                            if (
                                self.current_trajectory
                                and getattr(self.current_trajectory, "points", None)
                                and self.vr_enabled
                            ):
                                for idx, wp in enumerate(self.current_trajectory.points, start=1):
                                    pixdata = (
                                        arp.project(*ar_pose, wp.x, wp.y, wp.z, target_w, target_h,
                                                    self.ar_camera, ar_att)
                                        if ar_pose else None
                                    )
                                    if pixdata is None:
                                        continue
                                    x, y = pixdata.x, pixdata.y
                                    radius_x, radius_y = arp.marker_radii(pixdata, 900, 20, 250, 5)

                                    draw.ellipse(
                                        _ellipse_box(x, y, radius_x, radius_y),
                                        fill=(0, 200, 0),
                                        outline=(0, 255, 0),
                                        width=3,
                                    )
                                    draw.ellipse(
                                        _ellipse_box(x, y, radius_x + 2, radius_y + 2),
                                        outline=(0, 255, 255),
                                        width=2,
                                    )

                                    text = getattr(wp, "name", None) or f"P{idx}"
                                    draw.text(
                                        (x - 20, y - radius_y - 15),
                                        text,
                                        fill=(255, 255, 255),
                                        font=_overlay_font(17),
                                        anchor="ls",
                                        stroke_width=1,
                                        stroke_fill=(0, 0, 0),
                                    )
                                    draw.text(
                                        (x - 15, y + radius_y + 15),
                                        arp.distance_label(pixdata),
                                        fill=(200, 255, 200),
                                        font=_overlay_font(14),
                                        anchor="ls",
                                    )

                    except Exception as vr_err:
                        print(f"Error overlay VR: {vr_err}")

                    buffer = BytesIO()
                    pil_img.save(buffer, format="JPEG", quality=82)

                    self.video_view.src = base64.b64encode(buffer.getvalue()).decode("utf-8")
                    try:
                        self._safe_control_update(self.video_view, "video_view.update")
                    except Exception:
                        self.closing = True
                        break

                    await asyncio.sleep(0.05)
                else:
                    target_w, target_h = self.video_display_size
                    pil_img = Image.new("RGB", (target_w, target_h), (0, 0, 0))
                    ImageDraw.Draw(pil_img).text(
                        (target_w // 2, target_h // 2),
                        "VIDEO SIGNAL LOST",
                        fill=(255, 0, 0),
                        font=_overlay_font(28),
                        anchor="ms",
                        stroke_width=1,
                        stroke_fill=(255, 0, 0),
                    )

                    buffer = BytesIO()
                    pil_img.save(buffer, format="JPEG", quality=80)

                    self.video_view.src = base64.b64encode(
                        buffer.getvalue()
                    ).decode("utf-8")

                    try:
                        self._safe_control_update(
                            self.video_view, "video_view.update"
                        )
                    except Exception:
                        self.closing = True
                        break

                    black_visible = True
                    await asyncio.sleep(0.05)
                    
            except asyncio.CancelledError:
                return
            except Exception as e:
                if not self.closing:
                    print(f"Error Render Video: {e}")

            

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
                    v_mode = vehicle.mode.name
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
                            self.btn_takeoff.text = "TAKEOFF"
                            self.btn_takeoff.bgcolor = "#3b8ed0"
                            self.btn_land.text = "LAND"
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
                            self.btn_takeoff.text = "FLYING"
                            self.btn_takeoff.bgcolor = "gray"
                            self.btn_land.text = "LAND"

                    self._update_link_status(vehicle)
                    status_text = f"MODE: {vehicle.mode.name}\nARMED: {vehicle.armed}"
                    # Battery, GPS and identity for the pre-flight checks ("—" = unknown).
                    try:
                        batt = vehicle.battery
                        volt = f"{batt.voltage:.2f} V" if batt and batt.voltage is not None else "—"
                        level = f"{batt.level} %" if batt and batt.level is not None and batt.level >= 0 else "—"
                    except Exception:
                        volt, level = "—", "—"
                    try:
                        gps = vehicle.gps_0
                        fix = gps.fix_type if gps and gps.fix_type is not None else "—"
                        sats = gps.satellites_visible if gps and gps.satellites_visible is not None else "—"
                    except Exception:
                        fix, sats = "—", "—"
                    ident = self.drone_manager.identity
                    sysid = ident[0] if ident else "—"
                    hb = vehicle.last_heartbeat
                    hb_text = f"{hb:.1f} s" if hb is not None else "—"
                    status_text += (f"\nBAT: {volt} · {level}\nGPS fix: {fix} · sats: {sats}"
                                    f"\nSYSID: {sysid} · HB: {hb_text}")
                    self.lbl_status.value = status_text
                    self.lbl_status.color = "#2ecc71" if vehicle.armed else "#e74c3c"

                    lat = vehicle.location.global_relative_frame.lat
                    lon = vehicle.location.global_relative_frame.lon
                    heading = vehicle.heading or 0
                    #print("DRONE POS:", lat, lon)
                    if lat is not None and lon is not None:
                        self._update_drone_on_map(lat, lon, heading)
                    # The map only moves to a recent 3D fix of the vehicle.
                    gps_fix = vehicle.gps_0.fix_type if vehicle.gps_0 else None
                    first_fix = self.map_follower.last_position is None
                    target = self.map_follower.update(
                        vehicle_position(lat, lon, gps_fix, self.drone_manager.gps_position_age_s()))
                    if target is not None and not await self._move_map_to(target):
                        self.map_follower.centred_on = None  # retry on the next update
                    if first_fix and self.map_follower.last_position is not None:
                        self._update_map_source_text()

                    alt = max(0, vehicle.location.global_relative_frame.alt or 0)
                    self.altitude_history.append(alt)
                    if len(self.altitude_history) > 120:
                        self.altitude_history = self.altitude_history[-120:]
                    #print("ALT HIST:", self.altitude_history)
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

                    self.lbl_mode.value = f"MODE: {vehicle.mode.name}"
                    alt_hud = vehicle.location.global_relative_frame.alt or 0
                    self.lbl_alt_hud.value = f"H: {alt_hud:.1f}m"

                    if self.drone_manager.home_location:
                        dist_hud = self.get_distance_metres(
                            vehicle.location.global_relative_frame,
                            self.drone_manager.home_location,
                        )
                        self.lbl_dist_hud.value = f"D: {dist_hud:.0f}m"

                    try:
                        vx, vy, vz = vehicle.velocity
                        speed_text = f"H: {math.hypot(vx, vy):.1f}m/s | V: {-vz:+.1f}m/s"
                    except Exception:
                        speed_text = "H: N/D | V: N/D"
                    self.lbl_speed.value = speed_text

                    #batt = 0
                    #try:
                    #    batt = vehicle.battery.level if vehicle.battery.level is not None else 0
                    #except Exception:
                    #    batt = 0
                    #batt_color = "#aaaaaa" if batt > 50 else "#e67e22" if batt > 20 else "#e74c3c"
                    #self.lbl_batt.value = f"BAT: {batt}%"
                    #self.lbl_batt.color = batt_color

                    if self.flight_start_time:
                        elapsed = int(time.time() - self.flight_start_time)
                        mins, secs = divmod(elapsed, 60)
                        self.lbl_time.value = f"T: {mins:02d}:{secs:02d}"
                    else:
                        self.lbl_time.value = "T: 00:00"

                    sats = 0
                    try:
                        sats = vehicle.gps_0.satellites_visible if vehicle.gps_0 else 0
                        sats = sats or 0
                    except Exception:
                        sats = 0
                    sat_color = "#aaaaaa" if sats >= 8 else "#e67e22" if sats >= 5 else "#e74c3c"
                    self.lbl_sats.value = f"SAT: {sats}"
                    self.lbl_sats.color = sat_color

                    #self._safe_update_map()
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
    def _build_placeholder_image_bytes(self) -> bytes:
        img = Image.new("RGB", (1280, 720), color=(18, 18, 18))
        draw = ImageDraw.Draw(img)
        buffer = BytesIO()
        img.save(buffer, format="JPEG", quality=85)
        return buffer.getvalue()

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
        #self._safe_update_map()
        self._safe_page_update()

    def _update_drone_on_map(self, lat, lon, heading):
        #print("UPDATE DRONE MARKER", lat, lon)
        if self.drone_marker is None:
            self.drone_icon_container = ft.Container(
                alignment=ft.Alignment(0, 0),
                rotate=heading * math.pi / 180,   # ← heading en radianes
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
            self.drone_marker.coordinates = fmap.MapLatitudeLongitude(lat, lon)
            self.drone_icon_container.rotate = heading * math.pi / 180 
        if not self.path_points or self._has_moved_significantly(
            self.path_points[-1], (lat, lon)
        ):
            self.path_points.append((lat, lon))

            if len(self.path_points) > 1500:
                self.path_points = self.path_points[-1500:]

            self.drone_path_layer.polylines = [
                fmap.PolylineMarker(
                    coordinates=[
                        fmap.MapLatitudeLongitude(p[0], p[1]) for p in self.path_points
                    ],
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
        #self._safe_update_map()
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
                self._show_message("Introduce una altura.", error=True)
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
            self._show_message(f"Altura inválida: {ex}", error=True)
            
    def _add_trajectory_point(self, lat: float, lon: float, alt: float):
        self.current_trajectory.add_point(lat, lon, alt)
        self.selected_waypoint_index = len(self.current_trajectory.obtain_points()) - 1
        self._rebuild_trajectory_layers()
        #self._safe_update_map()
        self._safe_page_update()

    # ========================================================
    # CONEXIÓN / VUELO
    # ========================================================
    def _connect_action(self, e=None):
        if self.closing:
            return
        if self.connection_thread and self.connection_thread.is_alive():
            return
        self.btn_connect.text = "CONECTANDO..."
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
        print(
            f"[PROFILES] Conectando con perfil '{profile.name}' ({profile.kind}): "
            f"{conn_string}"
        )

        try:
            if self.closing or self.connection_stop_event.is_set():
                return

            if self.drone_manager.link and self.drone_manager.link.is_connected and self.drone_manager.health.is_alive:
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
                    "No s'ha pogut establir la sessio Mavlink. Revisa la IP/Port.",
                )
        except Exception as e:
            self._safe_run_task(
                self._apply_connection_error,
                f"Error critic al connectar: {e}",
            )
        finally:
            try:
                current = threading.current_thread()
                if getattr(self, "connection_thread", None) is current:
                    self.connection_thread = None
            except Exception:
                print ("Error limpiando connection_thread:", sys.exc_info())
                pass


    async def _apply_connection_success(self):
        self.btn_connect.text = "ONLINE"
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
            self._show_message("TAKEOFF bloqueado: autoriza primero una sesión de control.", error=True)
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
        self.btn_takeoff.text = "EN PROCESO..."
        self.btn_takeoff.bgcolor = "gray"
        self._safe_page_update()

        
        
        try:
            target_alt = float(self.alt_slider.value)
        except Exception:
            target_alt = 2.5

        def takeoff_sequence():
            try:
                if self.takeoff_stop_event.is_set() or self.closing:
                    return
                success = self.drone_manager.arm_and_takeoff_safe(target_alt, mode="GUIDED", stop_event=self.takeoff_stop_event, closing_checker=lambda: self.closing,)

                if self.takeoff_stop_event.is_set() or self.closing:
                    return
                
                async def apply_result():
                    if self.takeoff_stop_event.is_set() or self.closing:
                        return
                    hover_only = (
                        self.selected_control_mode == DroneManager.CONTROL_TRAJECTORY
                        and (not self.current_trajectory or not self.current_trajectory.points)
                    )
                    if success and hover_only:
                        self._show_message("Despegue completado: estacionario en GUIDED (sin trayectoria).")
                        self.btn_takeoff.text = "FLYING"
                    elif success:
                        try:
                            task = self.drone_manager.start_selected_controller(self.current_trajectory)
                            if task == False:
                                self._show_message(
                                    "No se pudo activar el modo de control seleccionado.",
                                    error=True,
                                )
                        except Exception as ex:
                            self._show_message(f"Error iniciando control: {ex}", error=True)
                        self.btn_land.text = "LAND"
                        self.btn_takeoff.text = "FLYING"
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
                        self.btn_takeoff.text = "TAKEOFF"
                        self.btn_takeoff.bgcolor = "#3b8ed0"
                        self._show_message(
                            f"Despegue detenido: {self.drone_manager.last_error or 'sin confirmación'}",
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
                msg = f"{label} confirmado por el autopiloto."
            else:
                msg = f"{label} no ejecutado: {self.drone_manager.last_error}"
            self._safe_run_task(self._async_message, msg, not ok)

        threading.Thread(target=worker, name=f"cmd-{label.lower()}", daemon=True).start()

    async def _async_message(self, message, error=False):
        self._show_message(message, error=error)

    # ========================================================
    # CONTROL SESSION (CommandGuard)
    # ========================================================
    def _set_flying(self, flying):
        self._ui_flying = bool(flying)
        self.btn_takeoff.content = "FLYING" if flying else "TAKEOFF"

    def _refresh_control_ui(self, vehicle=None):
        guard = self.drone_manager.guard
        authorized = guard.state == cg.AUTHORIZED
        emergency = guard.state in (cg.AUTHORIZED, cg.SUSPENDED)
        self.control_status_text.value = guard.status_text()
        self.control_status_text.color = {cg.AUTHORIZED: "#fb7185", cg.SUSPENDED: "#e67e22"}.get(
            guard.state, "#f0b429")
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
            ft.Checkbox(label=text, value=False) for text in (
                "Piloto con mando RC presente y control manual verificado",
                "Zona despejada; hélices, estructura y batería inspeccionadas",
                "Comprobaciones pre-arm del autopiloto sin errores",
                "Failsafes del autopiloto configurados (RC, batería, GCS)",
                "Autorizo esta sesión de pruebas (caduca a los 20 min)",
            )
        ]
        # SITL variant: offered ONLY when the link proves an ArduPilot simulator (models.SimulationProvenance).
        # It replaces the physical items (RC pilot, propellers/airframe) by explicit simulation items; the
        # autopilot conditions (disarmed, pre-arm, GCS failsafe) are still enforced by CommandGuard.
        self.auth_sitl = False
        self.auth_checks_hw = self.auth_checks
        self.auth_checks_sitl = [
            ft.Checkbox(label=text, value=False, visible=False) for text in (
                "SIMULACIÓN: el enlace prueba un ArduPilot SITL (AUTOPILOT_VERSION de SITL, SIM_SPEEDUP, origen local, un solo autopiloto)",
                "Ningún vehículo físico (Cube Orange, Raspberry Pi, radio) está conectado a este equipo durante la prueba",
                "Comprobaciones pre-arm del autopiloto simulado sin errores",
                "Failsafe de estación de tierra del autopiloto simulado activo",
                "Autorizo esta sesión de pruebas EN SIMULACIÓN (caduca a los 20 min)",
            )
        ]
        self.auth_provenance_text = ft.Text("", size=12, color="#93c5fd", selectable=True)
        self.auth_sysid_field = ft.TextField(label="Escribe el SYSID del vehículo", width=260,
                                             dense=True, bgcolor="#1b1b1b", color="white")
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
                        ft.Text("Autorizar sesión de control", size=20, weight=ft.FontWeight.BOLD, color="white"),
                        ft.Text("Permite enviar comandos de vuelo (ARM, TAKEOFF, LAND, RTL, movimiento) a este "
                                "vehículo. Las comprobaciones del autopiloto no se omiten.",
                                color="#aaaaaa", size=12),
                        self.auth_identity_text,
                        self.auth_provenance_text,
                        *self.auth_checks,
                        *self.auth_checks_sitl,
                        self.auth_sysid_field,
                        self.auth_error_text,
                        ft.Row(alignment=ft.MainAxisAlignment.END, controls=[
                            ft.TextButton("Cancelar", on_click=self._close_authorize_dialog),
                            ft.Button("Autorizar", bgcolor="#c0392b", color="white",
                                      on_click=self._confirm_authorize),
                        ]),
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
        self.auth_identity_text.value = (
            f"Vehículo: SYSID {snap.system_id} · COMPID {snap.component_id} · "
            f"tipo MAV {snap.vehicle_type} · {version}\n"
            f"Modo {snap.mode} · {'ARMADO' if snap.armed else 'desarmado'} · GPS fix {snap.gps_fix} "
            f"({snap.satellites} sats) · último heartbeat {age}"
        )
        self.drone_manager.request_provenance()
        verdict, evidence = self.drone_manager.provenance()
        self.auth_sitl = verdict.verified
        for box in self.auth_checks_hw:
            box.visible = not self.auth_sitl
        for box in self.auth_checks_sitl:
            box.visible = self.auth_sitl
        if self.auth_sitl:
            self.auth_provenance_text.value = (
                f"SIMULACIÓN SITL VERIFICADA (SYSID {verdict.system[0]}): board/vendor/product/uid = 0, "
                f"SIM_SPEEDUP = {evidence.sim_speedup}, origen {sorted(evidence.source_hosts)}. "
                f"Pre-arm {'OK' if evidence.prearm_ok else 'NO superado'} · FS_GCS_ENABLE = {evidence.fs_gcs_enable}")
        else:
            self.auth_provenance_text.value = ("Vehículo tratado como HARDWARE (" + verdict.status + "): "
                                               + "; ".join(verdict.reasons))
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
                [bool(box.value) for box in self.auth_checks_sitl], str(self.auth_sysid_field.value or ""))
        else:
            decision = self.drone_manager.guard.authorize(
                [bool(box.value) for box in self.auth_checks_hw], str(self.auth_sysid_field.value or ""))
        if not decision:
            self.auth_error_text.value = decision.reason
            self._safe_page_update()
            return
        self.auth_dialog.visible = False
        self._refresh_control_ui()
        self._show_message("Sesión de control autorizada. Los comandos se registran en el log.")
        self._safe_page_update()

    def _revoke_session(self, e=None):
        self.drone_manager.guard.revoke("Revocada por el operador")
        self._refresh_control_ui()
        self._show_message("Sesión de control revocada: solo monitorización.")
        self._safe_page_update()
           

    # ========================================================
    # ARCHIVOS
    # ========================================================
    async def _save_trajectory_to_file(self, e=None):
        if not self.current_trajectory or not self.current_trajectory.points:
            self._show_message("No hay puntos en la trayectoria actual.", error=True)
            return

        try:
            data = self.current_trajectory.to_dict()
            payload = json.dumps(data, indent=2).encode("utf-8")

            file_path = await self.file_picker.save_file(
                dialog_title="Guardar trayectoria",
                file_name="trajectory.json",
                file_type=ft.FilePickerFileType.CUSTOM,
                allowed_extensions=["json"],
                src_bytes=payload if self.page.web else None,
            )

            if self.page.web:
                self._show_message("Trayectoria descargada correctamente.")
                return

            if not file_path:
                self._show_message("Guardado cancelado.", error=True)
                return

            with open(file_path, "wb") as f:
                f.write(payload)

            self._show_message("Trayectoria guardada correctamente.")

        except Exception as ex:
            self._show_message(f"Error al guardar archivo: {ex}", error=True)

    async def _load_trajectory_from_file(self, e=None):
        if self.closing:
            return

        try:
            files = await self.file_picker.pick_files(
                dialog_title="Importar trayectoria",
                with_data=True,
                allow_multiple=False,
                allowed_extensions=["json"],
            )

            if not files:
                self._show_message("No se seleccionó ningún archivo.", error=True)
                return

            selected = files[0]

            if self.page.web:
                if not selected.bytes:
                    self._show_message("No se pudo leer el contenido del archivo.", error=True)
                    return
                data = json.loads(selected.bytes.decode("utf-8"))
            else:
                with open(selected.path, "r", encoding="utf-8") as f:
                    data = json.load(f)

            self.current_trajectory = Trajectory.from_dict(data)
            points = self.current_trajectory.obtain_points()
            self.selected_waypoint_index = len(points) - 1 if points else None
            self._rebuild_trajectory_layers()
            self._safe_page_update()
            self._show_message("Trayectoria importada correctamente.")

        except Exception as ex:
            self._show_message(f"Error de archivo: {ex}", error=True)

    def _on_file_picker_result(self, e):
        if self.closing:
            return
        action = self.pending_file_action
        self.pending_file_action = None

        try:
            print (f"File Picker Result: action={action}, e={e}")
            if action == "save_trajectory":
                if not getattr(e, "path", None):
                    self.showmessage("No se recibió ruta de guardado.", error=True)
                    return
                file_path = e.path
                data = self.current_trajectory.to_dict()
                with open(file_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2)
                self._show_message("Trayectoria guardada correctamente.")

            elif action == "load_trajectory":
                if not e.files:
                    self.showmessage("No se seleccionó ningún archivo.", error=True)
                    return
                selected = e.files[0]
                if self.page.web:
                    if not selected.bytes:
                        self._show_message("No se pudo leer el contenido del archivo.", error=True)
                        return
                    data = json.loads(selected.bytes.decode("utf-8"))
                else:
                    with open(selected.path, "r", encoding="utf-8") as f:
                        data = json.load(f)

                self.current_trajectory = Trajectory.from_dict(data)
                points = self.current_trajectory.obtain_points()
                self.selected_waypoint_index = len(points) - 1 if points else None
                self._rebuild_trajectory_layers()
                #self._safe_update_map()
                self._safe_page_update()
                self._show_message("Trayectoria importada correctamente.")

        except Exception as ex:
            self._show_message(f"Error de archivo: {ex}", error=True)

    # ========================================================
    # MISIÓN .plan (solo visualización, sin transferencia)
    # ========================================================
    MISSION_STATUS_COLORS = {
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
                dialog_title="Importar misión QGroundControl (.plan)",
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
                with open(selected.path, "rb") as f:
                    data = f.read()
            plan = mplan.parse_plan_bytes(data, source_name=selected.name)
        except Exception as ex:
            self._show_message(f"No se pudo leer el archivo: {ex}", error=True)
            return

        self.mission_plan = plan
        self.mission_result = None  # a result belongs to one exact plan
        print(f"[MISION] {plan.source_name} sha256={plan.sha256} estado={plan.status} "
              f"errores={len(plan.errors)} avisos={len(plan.warnings)} · {plan.summary()}", flush=True)
        for issue in plan.issues:
            print(f"[MISION]   {issue.severity}: {issue}", flush=True)

        self._render_mission_plan()
        view = mplan.fit_view(plan)
        if view is not None:
            # Centring on the mission is a deliberate view change: stop following the drone.
            if self.map_follower.user_moved_map():
                self.follow_drone_switch.value = False
            self._update_map_source_text("centrado en la misión")
            await self._move_map_to(view)
        self._safe_page_update()
        if plan.errors:
            self._show_message(f"Misión rechazada: {len(plan.errors)} error(es). Revisa el panel.", error=True)
        else:
            self._show_message("Misión importada y validada (pendiente de simulación). No se ha enviado nada.")

    async def _import_sitl_result(self, e=None):
        """Reads a SITL result for the loaded plan. Display only: it never enables any command."""
        if self.closing or self.mission_plan is None:
            return
        try:
            files = await self.file_picker.pick_files(
                dialog_title="Importar resultado SITL (result.json)",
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
                result = sitl.assess(selected.bytes or b"", self.mission_plan, None, selected.name, verifier)
            else:
                result = sitl.load_result(selected.path, self.mission_plan, verifier)
            del key
        except Exception as ex:
            self._show_message(f"No se pudo leer el resultado: {ex}", error=True)
            return

        self.mission_result = result
        status = sitl.mission_status(self.mission_plan, result)
        print(f"[SITL] {result.source_name} sha256={result.result_sha256} run={result.run_id or '?'} "
              f"sintetico={result.synthetic} procedencia_verificada={result.provenance_verified} "
              f"resultado={result.outcome} estado_mision={status}", flush=True)
        print(f"[SITL]   procedencia: {result.provenance_note} · {key_note}", flush=True)
        for reason in result.rejections:
            print(f"[SITL]   rechazo: {reason}", flush=True)
        for reason in result.pending_reasons:
            print(f"[SITL]   pendiente: {reason}", flush=True)
        for ev in result.evidence:
            print(f"[SITL]   evidencia {ev.state}: {ev.path} {ev.detail}", flush=True)

        self._render_mission_plan()
        self._safe_page_update()
        self._show_message(sitl.OUTCOME_LABELS[result.outcome] + ".",
                           error=result.outcome in (sitl.RESULT_REJECTED, sitl.FAILED, sitl.UNTRUSTED_FAIL))

    def _clear_mission_plan(self, e=None):
        self.mission_plan = None
        self.mission_result = None
        self._render_mission_plan()
        self._safe_page_update()

    @staticmethod
    def _sitl_result_lines(r):
        lines = []
        if r.synthetic:
            lines.append("⚠ RESULTADO SINTÉTICO DE PRUEBA: solo prueba el lector, no valida la misión.")
        elif not r.provenance_verified:
            lines.append(f"⚠ Procedencia no verificada ({r.provenance_note}). "
                         "No cambia el estado de la misión.")
        else:
            lines.append(f"✔ Procedencia: {r.provenance_note}. Autentica el resultado con la clave "
                         "compartida; no demuestra por sí solo que Gazebo ejecutara la misión.")
        lines += [f"✖ {x}" for x in r.rejections] + [f"⚠ {x}" for x in r.pending_reasons]
        if r.run_id:
            lines.append(f"Ejecución {r.run_id} · {r.vehicle_id or '?'} · {r.simulator or '?'} · {r.created_at}")
        if r.verdict:
            lines.append(f"Veredicto {r.verdict.upper()} · ejecución {r.execution_status}")
        lines += [f"  · {x}" for x in r.verdict_reasons]
        if r.transformed:
            lines += [f"  ↻ {x}" for x in r.transformations]
        marks = {"pass": "✔", "fail": "✖", "not_evaluated": "–"}
        for c in r.criteria:
            measured = (f" {c['measured']}{c.get('unit', '')}" if "measured" in c else "")
            limit = (f" (límite {c['threshold']}{c.get('unit', '')})" if "threshold" in c else "")
            lines.append(f"{marks[c['result']]} {c['id']}{measured}{limit}")
        for name, m in r.metrics.items():
            lines.append(f"  {name}: {m['value']:g} {m['unit']}")
        ev_marks = {sitl.EV_OK: "✔", sitl.EV_MISMATCH: "✖", sitl.EV_BAD_PATH: "✖",
                    sitl.EV_MISSING: "?", sitl.EV_NOT_CHECKED: "?"}
        for ev in r.evidence:
            lines.append(f"{ev_marks[ev.state]} evidencia {ev.path} ({ev.state})")
        lines.append(f"resultado sha256 {r.result_sha256[:16]}…")
        lines.append("Un resultado importado no autoriza ninguna ejecución física.")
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
            self.mission_status_text.value = "Sin misión cargada"
            self.mission_status_text.color = "#aaaaaa"
            self.mission_summary_text.visible = False
            self.mission_issues_text.visible = False
            return

        status = sitl.mission_status(plan, result)
        color = self.MISSION_STATUS_COLORS[status]
        label = mplan.STATUS_LABELS[status]
        if status == mplan.PENDING and result is not None and result.outcome != sitl.RESULT_REJECTED:
            label = "Pendiente de validación SITL real"
        self.mission_status_text.value = f"● {label}"
        self.mission_status_text.color = color
        self.mission_summary_text.value = f"{plan.source_name}\n{plan.summary()}"
        self.mission_summary_text.visible = True
        lines = []
        if plan.rejection_kind:
            lines.append(mplan.REJECTION_LABELS[plan.rejection_kind] + ":")
        lines += [f"✖ {i}" for i in plan.errors] + [f"⚠ {i}" for i in plan.warnings]
        if not lines:
            lines = ["✔ Formato, comandos y vehículo verificados."]
        lines.append(f"sha256 {plan.sha256[:16]}…")
        self.mission_issues_text.value = "\n".join(lines)
        self.mission_issues_text.visible = True

        if result is not None:
            outcome_colors = {sitl.VALIDATED: "#22c55e", sitl.FAILED: "#ef4444",
                              sitl.UNTRUSTED_PASS: "#a3e635", sitl.UNTRUSTED_FAIL: "#fb923c",
                              sitl.SYNTHETIC_PASS: "#c084fc", sitl.SYNTHETIC_FAIL: "#c084fc",
                              sitl.UNVERIFIED: "#facc15", sitl.RESULT_REJECTED: "#f97316"}
            self.mission_result_title.value = sitl.OUTCOME_LABELS[result.outcome]
            self.mission_result_title.color = outcome_colors[result.outcome]
            self.mission_result_text.value = "\n".join(self._sitl_result_lines(result))

        line_color = {mplan.REJECTED: "#f97316", mplan.SIM_VALIDATED: "#22c55e"}.get(status, "#06b6d4")
        latlon = lambda p: fmap.MapLatitudeLongitude(p[0], p[1])
        polylines = []
        if len(plan.path()) > 1:
            polylines.append(fmap.PolylineMarker(coordinates=[latlon(p) for p in plan.path()],
                                                 color=line_color, border_color="#0b1220",
                                                 border_stroke_width=1, stroke_width=4))
        if plan.return_leg():
            polylines.append(fmap.PolylineMarker(coordinates=[latlon(p) for p in plan.return_leg()],
                                                 color="#94a3b8", stroke_width=2,
                                                 stroke_pattern=fmap.DashedStrokePattern(segments=[8, 6])))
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
        self.drone_path_layer.polylines = []
        self.drone_marker_layer.markers = []
        self.drone_marker = None
        self._refresh_altitude_chart()
        #._safe_update_map()
        self._safe_page_update()

    def _on_connection_error(self, message):
        self.btn_connect.text = "CONNECTAR"
        self.btn_connect.disabled = False
        self.btn_connect.bgcolor = "#28a745"
        self.profile_dropdown.disabled = False
        self.link_status_text.value = "MAVLink: error de conexión"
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
        self.video_thread_running = False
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
            print("Cierre de la interfaz con el vehículo armado o con sesión de control: se conserva el enlace "
                  "MAVLink y la supervisión; sesión SUSPENDIDA (solo LAND/RTL). Pulsa CONECTAR para recuperarlo.")
            print("Limpieza de la interfaz finalizada (DroneManager conservado).")
            return
        try:
            if getattr(self.drone_manager, "health", None):
                # Detiene el monitor para que el cierre de la interfaz no
                # dispare el callback de pérdida de enlace (sin comandos).
                self.drone_manager.health.stop()
        except Exception as e:
            print(f"Error health.stop(): {e}")

        try:
            if getattr(self.drone_manager, "kb_controller", None):
                self.drone_manager.kb_controller.stop()
        except Exception as e:
            print(f"Error kb_controller.stop(): {e}")

        # 3) desconexión MAVLink completa
        print("Cerrando la interfaz y limpiando conexiones locales; no se envían comandos de vuelo.")

        # Cerrar la interfaz no debe enviar comandos de vuelo.
        # El control del vehículo y sus failsafes se gestionan
        # independientemente del cierre de SafeFlight Desktop.

        # 5) join threads
        try:
            if getattr(self, "_kb_thread", None) and self._kb_thread.is_alive():
                self._kb_thread.join(timeout=2)
        except Exception as e:
            print(f"Error join kb_thread: {e}")
            
        try:
            if getattr(self, "takeoff_thread", None) and self.takeoff_thread.is_alive():
                self.takeoff_thread.join(timeout=3)
        except Exception as e:
            print(f"Error join takeoff_thread: {e}")
            
        try:
            if getattr(self, "connection_thread", None) and self.connection_thread.is_alive():
                self.connection_thread.join(timeout=3)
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
            if getattr(dm, "kbcontroller", None):
                dm.kb_controller.stop()
        except Exception:
            print ("Error deteniendo kb_controller:", sys.exc_info())
            pass

        try:
            if getattr(dm, "link", None):
                try:
                    if getattr(dm.link, "vehicle", None):
                        dm.link.vehicle.close()
                except Exception:
                    print ("Error cerrando vehicle:", sys.exc_info())
                    pass

                # DroneConnection has no close(); the vehicle was closed above.
                dm.link.vehicle = None
                dm.link.is_connected = False
        except Exception:
            print ("Error limpiando link:", sys.exc_info())
            pass

        try:
            dm.link = None
        except Exception:
            pass

        try:
            dm.homelocation = None
        except Exception:
            print ("Error limpiando home_location:", sys.exc_info())
            pass

        _g_drone_manager = None
        self.drone_manager = None
        self.is_updating = False
        self.drone_marker = None
        self.drone_path_layer = None
        self.flight_start_time = None
        self.path_points: List[Tuple[float, float]] = []
        self.last_heading = -1
        self.altitude_history: List[float] = []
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
            points = [
                fch.LineChartDataPoint(i, float(v))
                for i, v in enumerate(sliced)
            ]
            data_min = min(sliced)
            data_max = max(sliced)
            margin = max(0.5, (data_max - data_min) * 0.15)
            min_y = data_min - margin
            max_y = data_max + margin
            max_x = max(1, len(sliced) - 1)

        self.alt_chart.data_series = [
            fch.LineChartData(
                points=points,           # ← "points" en vez de "data"
                stroke_width=3,          # ← más gruesa
                color="#3498db",
                curved=True,             # ← suavizada
                rounded_stroke_cap=True, # ← extremos redondeados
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
            status.value = "Sigue habiendo otra sesión abierta."
            page.update()

    status = ft.Text("", color="#fbbf24")
    page.title = "SafeFlight Desktop - sesión ocupada"
    page.theme_mode = ft.ThemeMode.DARK
    page.bgcolor = "#111111"
    page.vertical_alignment = ft.MainAxisAlignment.CENTER
    page.horizontal_alignment = ft.CrossAxisAlignment.CENTER
    page.add(
        ft.Column(
            [
                ft.Text("SafeFlight ya está abierto en otra pestaña o equipo", size=22, weight=ft.FontWeight.BOLD),
                ft.Text(
                    "Solo se permite una sesión a la vez: el enlace con el vehículo y el vídeo son únicos.\n"
                    "Cierra o recarga la otra pestaña y pulsa Reintentar."
                ),
                ft.Button("Reintentar", on_click=retry),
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
        "app": "SafeFlight Desktop",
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

    def pyav_h264():
        if "h264" not in av.codecs_available:
            raise RuntimeError("H.264 decoder not available in PyAV build")
        return f"av {av.__version__}, h264 decoder available"

    check("assets", lambda: require_file(res / "assets" / "drone_icon.png"))
    check("stream_sdp_template", lambda: require_file(res / "stream.sdp"))
    check("pyav", pyav_h264)
    def mavlink_dialects():
        import importlib
        for name in ("pymavlink.dialects.v10.ardupilotmega", "pymavlink.dialects.v20.ardupilotmega"):
            importlib.import_module(name)
        return "MAVLink 1 and MAVLink 2 ardupilotmega dialects available"

    def overlay_font():
        font = _overlay_font(14)
        if not isinstance(font, ImageFont.FreeTypeFont):
            raise RuntimeError("Pillow without FreeType: video overlay text cannot be scaled")
        return "Pillow FreeType font for video overlay"

    check("overlay_font", overlay_font)
    check("mavlink_dialects", mavlink_dialects)
    check("flet", lambda: ft.__version__ if hasattr(ft, "__version__") else "imported")

    def profiles_roundtrip():
        with tempfile.TemporaryDirectory() as tmp:
            store = ProfileStore(config_dir=tmp, environ={}).load()
            store.save()
            again = ProfileStore(config_dir=tmp, environ={}).load()
            return [p.id for p in again.profiles]
    check("profile_store", profiles_roundtrip)
    check("user_config_dir", lambda: str(user_config_dir()))

    report["ok"] = ok
    text = json.dumps(report, indent=2, ensure_ascii=False)
    if "--self-check-output" in sys.argv:
        index = sys.argv.index("--self-check-output") + 1
        if index < len(sys.argv):
            with open(sys.argv[index], "w", encoding="utf-8") as handle:
                handle.write(text + "\n")
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    if "--self-check" in sys.argv:
        sys.exit(run_self_check())
    start_session_log()
    ft.context.disable_auto_update()
    if "--fleet" in sys.argv:
        from models.NativeLifetime import bind_frontend_lifetime
        bind_frontend_lifetime()
        from ui.FleetApp import main as fleet_main
        ft.run(fleet_main)
    else:
        ft.run(main)
