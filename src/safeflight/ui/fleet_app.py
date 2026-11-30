"""SafeFlight's optional fleet view. All flight actions capture a vehicle and
connection generation before running in a worker. Selection cannot retarget
an action already in progress. Default single-drone UI is untouched.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import os
from dataclasses import replace
from datetime import UTC, datetime

import flet as ft
import flet_map as fm
from PIL import Image

from safeflight import i18n
from safeflight.camera.virtual_photo_album import read_photo_report
from safeflight.config.connection_profiles import redact_url
from safeflight.config.map_view import vehicle_position
from safeflight.fleet.fleet import Fleet, VehicleConfig
from safeflight.fleet.fleet_video import FleetVideo
from safeflight.i18n import t
from safeflight.link.isolated_connection import Endpoint
from safeflight.safety import command_guard as cg
from safeflight.supervisor.exchange import ExchangeReader
from safeflight.supervisor.fleet_adapter import SupervisorFleetAdapter
from safeflight.supervisor.mission import read_snapshot_file
from safeflight.supervisor.observation import document_relation, parse_observation
from safeflight.ui.live_video import LiveVideo

COLORS = ["#38bdf8", "#c084fc", "#34d399", "#fb923c"]
_shared_fleet = None


class FleetApp:
    def __init__(self, page, fleet=None):
        global _shared_fleet
        if fleet is None:
            _shared_fleet = _shared_fleet or Fleet.load()
            fleet = _shared_fleet
        self.fleet, self.page = fleet, page
        self.adapter = SupervisorFleetAdapter(fleet)
        self.observation_adapter = SupervisorFleetAdapter(fleet)
        self.closed = False
        self.pending = {}
        self.videos, self.images, self.labels = {}, {}, {}
        # RTSP sources use the native player; its slot in each card never moves (ui/LiveVideo.py).
        self.live, self.media_slots, self.image_layers = {}, {}, {}
        page.title = t("SafeFlight · Flota SITL")
        i18n.apply_to_page(page)
        page.theme_mode = ft.ThemeMode.DARK
        page.bgcolor = "#09111f"
        page.padding = 18
        page.on_disconnect = self.close
        page.on_close = self.close
        if not page.web:
            page.window.prevent_close = True
            page.window.on_event = self.window_event
        self.message = ft.Text(
            t("Selecciona un vehículo y conecta su enlace."), color="#93c5fd", selectable=True
        )
        self.selector = ft.Dropdown(
            label=t("Vehículo bajo control manual"),
            value=fleet.active_id,
            options=[
                ft.DropdownOption(key=k, text=s.config.name + " · " + k)
                for k, s in fleet.vehicles.items()
            ],
            on_select=self.select,
        )
        self.active_title = ft.Text(size=21, weight=ft.FontWeight.BOLD)
        self.status = ft.Text(selectable=True, size=12)
        self.global_status = ft.Text(size=12, color="#5eead4")
        self.return_status = ft.Text(size=12, selectable=True)
        self.speed_status = ft.Text(size=12, selectable=True)
        self.speed_input = ft.TextField(
            label=t("Consigna horizontal GUIDED (m/s)"),
            value="1.0",
            dense=True,
            on_change=lambda e: None,
        )
        self.ceiling_input = ft.TextField(
            label=t("Techo relativo validado del ensayo (m; vacío = sin límite acreditado)"),
            dense=True,
            on_change=lambda e: None,
        )
        self.cards = ft.Row(wrap=True)
        for i, (key, session) in enumerate(fleet.vehicles.items()):
            self.add_card(key, session, i)
        self.photo_data, self.photo_images, self.photo_labels = {}, {}, {}
        self.photo_attributions, self.photo_detail_buttons = {}, {}
        self.photo_load_generation = 0
        self.photo_cards = ft.Row(wrap=True, vertical_alignment=ft.CrossAxisAlignment.START)
        for key, session in fleet.vehicles.items():
            self.add_photo_card(key, session)
        self.photo_path = ft.TextField(
            label=t("Informe de fotografías virtuales (report.json)"), on_change=lambda e: None
        )
        self.photo_status = ft.Text(
            t("OFFLINE · sin fotografías importadas. AGL local no disponible."), selectable=True
        )
        self.photo_view = ft.Column(
            expand=True,
            visible=False,
            scroll=ft.ScrollMode.AUTO,
            controls=[
                ft.Text(
                    t("Fotografías virtuales · archivos externos"),
                    size=20,
                    weight=ft.FontWeight.BOLD,
                ),
                ft.Text(
                    t(
                        "Solo lectura. Estas imágenes no son vídeo ni telemetría LIVE y no autorizan vuelo."
                    ),
                    color="#fbbf24",
                ),
                self.photo_path,
                ft.Button(t("Cargar fotografías"), on_click=self.load_photos),
                self.photo_status,
                self.photo_cards,
            ],
        )
        self.markers, self.paths = fm.MarkerLayer(markers=[]), fm.PolylineLayer(polylines=[])
        self.map = fm.Map(
            initial_center=fm.MapLatitudeLongitude(41.388, 2.169),
            initial_zoom=17,
            on_tap=self.map_click,
            expand=True,
            layers=[
                fm.TileLayer(
                    url_template="https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
                    user_agent_package_name="org.safeflight.desktop",
                ),
                self.paths,
                self.markers,
            ],
        )
        self.draw = ft.Checkbox(
            label=t("Dibujar trayectoria del vehículo seleccionado"), value=False
        )
        self.waypoints = ft.TextField(
            label=t("Trayectoria GUIDED · una línea: lat, lon, altura (m)"),
            multiline=True,
            min_lines=3,
            max_lines=5,
            on_change=lambda e: None,
        )
        self.altitude = ft.TextField(
            label=t("Altura TAKEOFF / punto del mapa (1–10 m)"),
            value="3",
            dense=True,
            on_change=lambda e: None,
        )
        self.transport = ft.Dropdown(
            label=t("Transporte"),
            options=[ft.DropdownOption("tcp"), ft.DropdownOption("udp")],
            dense=True,
        )
        self.host = ft.TextField(label=t("IP del simulador"), dense=True, on_change=lambda e: None)
        self.remote_port = ft.TextField(
            label=t("Puerto del simulador"), dense=True, on_change=lambda e: None
        )
        self.local_port = ft.TextField(
            label=t("Puerto local UDP (0 = automático)"), dense=True, on_change=lambda e: None
        )
        self.sysid = ft.TextField(label=t("SYSID esperado"), dense=True, on_change=lambda e: None)
        self.video = ft.TextField(
            label=t("Vídeo · sim:etiqueta / rtsp://…"), dense=True, on_change=lambda e: None
        )
        self.supervisor_path = ft.TextField(
            label=t("Archivo de estado del supervisor TFG"), dense=True, on_change=lambda e: None
        )
        self.mission_import_status = ft.Text(t("Sin snapshot de misión importado"), selectable=True)
        exchange_directory = os.environ.get("TFG_SAFEFLIGHT_EXCHANGE_DIR", "")
        self.exchange_path = ft.TextField(
            label=t("Directorio de intercambio TFG"), value=exchange_directory, dense=True
        )
        self.exchange_reader = None
        self.exchange_status = ft.Text(
            t("Observación detenida · solo se lee current.json · sin autoridad ni LIVE"),
            selectable=True,
            size=12,
        )
        self.exchange_updates = 0
        if exchange_directory:
            try:
                self.exchange_reader = ExchangeReader(exchange_directory)
                self.exchange_status.value = t(
                    "Observación configurada por TFG_SAFEFLIGHT_EXCHANGE_DIR · esperando current.json"
                )
            except ValueError as exc:
                self.exchange_status.value = t("Intercambio RECHAZADO · ") + str(exc)
        self.mission_title = ft.Text(size=19, weight=ft.FontWeight.BOLD, selectable=True)
        self.mission_basis = ft.Text(selectable=True, size=12)
        self.mission_vehicle_cards = ft.Row(
            wrap=True, vertical_alignment=ft.CrossAxisAlignment.START
        )
        self.mission_timeline = ft.Text(selectable=True, size=12, font_family="Consolas")
        self.mission_view = ft.Column(
            expand=True,
            visible=False,
            scroll=ft.ScrollMode.AUTO,
            controls=[
                ft.Text(
                    t("Misión del Supervisor · datos externos"), size=20, weight=ft.FontWeight.BOLD
                ),
                ft.Text(
                    t(
                        "SOLO LECTURA · sin autoridad local · ningún snapshot habilita ARM o TAKEOFF"
                    ),
                    color="#fbbf24",
                ),
                self.exchange_path,
                ft.Row(
                    wrap=True,
                    controls=[
                        ft.Button(t("Observar current.json"), on_click=self.start_exchange),
                        ft.Button(t("Detener observación"), on_click=self.stop_exchange),
                    ],
                ),
                self.exchange_status,
                self.supervisor_path,
                ft.Button(t("Cargar estado TFG (solo lectura)"), on_click=self.load_supervisor),
                self.mission_import_status,
                self.mission_title,
                self.mission_basis,
                self.mission_vehicle_cards,
                ft.Text(
                    t("Timeline de evidencias · timestamps originales"),
                    size=16,
                    weight=ft.FontWeight.BOLD,
                ),
                self.mission_timeline,
            ],
        )
        self._mission_render_key = None
        self.observation_path = ft.TextField(
            label=t("Directorio de observaciones TFG"), value=exchange_directory, dense=True
        )
        self.observation_reader = None
        self.observation_updates = 0
        self.observation_accepted_digest = None
        self.observation_status = ft.Text(
            t("Lector detenido · observation.json separado de current.json"),
            selectable=True,
            size=12,
        )
        if exchange_directory:
            try:
                self.observation_reader = ExchangeReader(
                    exchange_directory,
                    filename="observation.json",
                    document_parser=parse_observation,
                )
            except ValueError as exc:
                self.observation_status.value = t("Observación RECHAZADA · ") + str(exc)
        self.observation_title = ft.Text(
            t("Sin observaciones"), size=19, weight=ft.FontWeight.BOLD, selectable=True
        )
        self.observation_clock = ft.Text(selectable=True, size=12)
        self.observation_relation = ft.Text(selectable=True, size=12, color="#fbbf24")
        self.observation_selector = ft.Dropdown(
            label=t("Vehículo observado (solo consulta)"),
            options=[],
            dense=True,
            on_select=lambda e: self.select_observation(e.control.value),
        )
        self.observation_selected = None
        self.observation_widget_cache = {}
        self.observation_cards = ft.Row(wrap=True, vertical_alignment=ft.CrossAxisAlignment.START)
        self.observation_details = ft.Text(selectable=True, size=12)
        self.observation_markers, self.observation_paths = (
            fm.MarkerLayer(markers=[]),
            fm.PolylineLayer(polylines=[]),
        )
        self.observation_map = fm.Map(
            initial_center=fm.MapLatitudeLongitude(0, 0),
            initial_zoom=19,
            height=330,
            layers=[
                fm.TileLayer(
                    url_template="https://services.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
                    user_agent_package_name="org.safeflight.desktop",
                ),
                self.observation_paths,
                self.observation_markers,
            ],
        )
        self.observation_map_legend = ft.Text(
            t("Mapa: Esri World Imagery y proveedores · sin posiciones recibidas"), size=11
        )
        self.observation_center_pending = False
        self.observation_centered_run = None
        self.observation_centered_ids = set()
        self._observation_render_key = None
        self.observation_view = ft.Column(
            expand=True,
            visible=False,
            scroll=ft.ScrollMode.AUTO,
            controls=[
                self.observation_title,
                ft.Text(
                    t(
                        "SOLO CONSULTA · no es una conexión operativa · las fotografías sintéticas no pertenecen a este vuelo"
                    ),
                    color="#fbbf24",
                    size=12,
                ),
                ft.Row(
                    wrap=True,
                    controls=[
                        ft.Container(width=400, content=self.observation_path),
                        ft.Button(t("Observar observation.json"), on_click=self.start_observation),
                        ft.Button(
                            t("Detener lector de observaciones"), on_click=self.stop_observation
                        ),
                    ],
                ),
                self.observation_status,
                self.observation_clock,
                self.observation_relation,
                ft.Row(
                    wrap=True,
                    controls=[
                        ft.Container(width=340, content=self.observation_selector),
                        ft.TextButton(
                            t("Centrar observaciones"), on_click=self.request_observation_center
                        ),
                    ],
                ),
                self.observation_map,
                self.observation_map_legend,
                self.observation_cards,
                self.observation_details,
            ],
        )
        self.connect_button = ft.Button(t("Conectar"), on_click=self.connect)
        self.auth_button = ft.Button(t("Autorizar SITL"), on_click=self.open_auth)
        self.takeoff_button = ft.Button("TAKEOFF", on_click=lambda e: self.dispatch("TAKEOFF"))
        self.path_button = ft.Button(t("Ejecutar GUIDED"), on_click=lambda e: self.dispatch("PATH"))
        flight_controls = ft.Row(
            wrap=True,
            controls=[
                self.takeoff_button,
                self.path_button,
                ft.Button("GUIDED", on_click=lambda e: self.dispatch("GUIDED")),
                ft.Button("ARM", on_click=lambda e: self.dispatch("ARM")),
                ft.Button("LAND", on_click=lambda e: self.dispatch("LAND")),
                ft.Button("RTL", on_click=lambda e: self.dispatch("RTL")),
                ft.TextButton(t("Detener trayectoria"), on_click=self.stop_path),
            ],
        )
        self.normal_buttons = flight_controls.controls[:4]
        self.emergency_buttons = flight_controls.controls[4:6]
        for button in self.normal_buttons + self.emergency_buttons:
            button.disabled = True
        manual = ft.Row(
            wrap=True,
            controls=[
                ft.TextButton(label, on_click=lambda e, k=key: self.dispatch_manual(k))
                for label, key in [
                    (t("↑ Adelante"), "up"),
                    (t("↓ Atrás"), "down"),
                    (t("← Izquierda"), "left"),
                    (t("→ Derecha"), "right"),
                ]
            ],
        )
        left = ft.Container(
            width=370,
            padding=14,
            bgcolor="#121e30",
            border_radius=12,
            content=ft.Column(
                scroll=ft.ScrollMode.AUTO,
                controls=[
                    self.selector,
                    self.active_title,
                    self.status,
                    self.return_status,
                    self.speed_status,
                    ft.Row(
                        [
                            self.connect_button,
                            ft.TextButton(t("Desconectar"), on_click=self.disconnect),
                        ]
                    ),
                    ft.Row([self.auth_button, ft.TextButton(t("Revocar"), on_click=self.revoke)]),
                    self.altitude,
                    self.speed_input,
                    ft.TextButton(t("Aplicar consigna horizontal"), on_click=self.apply_speed),
                    flight_controls,
                    ft.Text(t("Manual: pulsos de 250 ms al vehículo seleccionado"), size=11),
                    manual,
                    ft.Divider(),
                    self.draw,
                    self.waypoints,
                    ft.Row(
                        [
                            ft.Button(t("Asignar trayectoria"), on_click=self.assign_path),
                            ft.TextButton(t("Vaciar"), on_click=self.clear_path),
                        ]
                    ),
                    ft.Divider(),
                    ft.Text(t("Conexión y vídeo independientes"), weight=ft.FontWeight.BOLD),
                    self.transport,
                    self.host,
                    self.remote_port,
                    self.local_port,
                    self.sysid,
                    self.video,
                    self.ceiling_input,
                    ft.Button(t("Guardar configuración"), on_click=self.save_config),
                    ft.TextButton(t("Añadir vehículo"), on_click=self.add_vehicle),
                    ft.Divider(),
                    ft.TextButton(
                        t("Ver misión del Supervisor"), on_click=lambda e: self.show_view("mission")
                    ),
                    ft.Text(
                        t(
                            "La flota solo autoriza simuladores locales verificados. El checklist físico sigue disponible en la vista individual."
                        ),
                        size=11,
                    ),
                ],
            ),
        )
        self.operation_view = ft.Column(
            expand=True,
            controls=[
                self.cards,
                ft.Container(
                    content=self.map,
                    expand=True,
                    border_radius=12,
                    clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
                ),
                ft.Text(
                    t(
                        "Mapa: Esri World Imagery y proveedores · Colores por vehículo y trayectoria. Los clics editan; ejecutar requiere autorización."
                    ),
                    size=11,
                ),
            ],
        )
        self.viewer_navigation = ft.Row(
            [
                ft.TextButton(t("Operación local"), on_click=lambda e: self.show_view("operation")),
                ft.TextButton(
                    t("Fotografías virtuales"), on_click=lambda e: self.show_view("photos")
                ),
                ft.TextButton(
                    t("Misión del Supervisor"), on_click=lambda e: self.show_view("mission")
                ),
                ft.TextButton(
                    t("Replay / observación"), on_click=lambda e: self.show_view("observation")
                ),
            ]
        )
        self.viewer = ft.Column(
            expand=True,
            controls=[
                self.viewer_navigation,
                self.operation_view,
                self.photo_view,
                self.mission_view,
                self.observation_view,
            ],
        )
        page.add(
            ft.Column(
                expand=True,
                controls=[
                    ft.Row(
                        [
                            ft.Text("SafeFlight", size=30, weight=ft.FontWeight.BOLD),
                            ft.Text(t("FLOTA · SIMULACIÓN"), color="#5eead4", size=16),
                        ]
                    ),
                    self.message,
                    self.global_status,
                    ft.Row(
                        expand=True,
                        vertical_alignment=ft.CrossAxisAlignment.START,
                        controls=[left, self.viewer],
                    ),
                ],
            )
        )
        self.load_selected()
        for key, session in fleet.vehicles.items():
            if session.config.video_source.startswith(("rtsp://", "rtsps://")):
                self.attach_video(key, session.config.video_source)
        fleet.start()
        page.run_task(self.refresh)
        page.run_task(self.watch_exchange)
        page.run_task(self.watch_observation)

    def add_card(self, key, session, index):
        buffer = io.BytesIO()
        Image.new("RGB", (640, 360), "#121e30").save(buffer, "JPEG")
        self.placeholder = buffer.getvalue()
        label = ft.Text(key, color=COLORS[index % len(COLORS)], size=12, selectable=True)
        self.labels[key] = label
        self.images[key] = ft.Image(
            src=self.placeholder,
            width=300,
            height=169,
            fit=ft.BoxFit.CONTAIN,
            semantics_label=t("Vídeo ") + key,
        )
        self.image_layers[key] = ft.Container(content=self.images[key], bgcolor="black")
        self.media_slots[key] = ft.Stack(
            width=300, height=169, fit=ft.StackFit.EXPAND, controls=[self.image_layers[key]]
        )
        self.cards.controls.append(
            ft.Container(
                padding=8,
                border_radius=10,
                bgcolor="#121e30",
                content=ft.Column(
                    tight=True,
                    controls=[
                        ft.TextButton(
                            session.config.name + " · " + key,
                            on_click=lambda e, k=key: self.select_id(k),
                        ),
                        self.media_slots[key],
                        label,
                    ],
                ),
            )
        )
        # RTSP players are created once the card is on the page (see __init__).
        if not session.config.video_source.startswith(("rtsp://", "rtsps://")):
            self.attach_video(key, session.config.video_source)

    def attach_video(self, key, source):
        """'sim:' sources are drawn by FleetVideo; RTSP sources use the native player.

        A card's native player, once created, is never removed (that would break the
        client's player engine, see ui/LiveVideo.py): for a synthetic source it is paused
        and the synthetic picture is shown on top of it."""
        old_video = self.videos.pop(key, None)
        if old_video:
            old_video.close()
        slot, image_layer = self.media_slots[key], self.image_layers[key]
        if source.startswith(("rtsp://", "rtsps://")):
            image_layer.visible = False
            live = self.live.get(key)
            if live is None:
                live = self.live[key] = LiveVideo(
                    updater=self._update_control,
                    fit=ft.BoxFit.CONTAIN,
                    web=bool(getattr(self.page, "web", False)),
                )
                slot.controls.insert(0, live.control)  # under the image layer, never moved again
                self._update_control(slot)  # the player is created once its slot is on the page
            else:
                self._update_control(image_layer)
            live.set_source(source)
        else:
            if key in self.live:
                self.live[key].set_source(None)
            self.images[key].src = self.placeholder
            image_layer.visible = True
            self._update_control(image_layer)
            self.videos[key] = FleetVideo(key, source).start()

    @staticmethod
    def _update_control(control):
        # Not on the page yet: it is sent with the first page update.
        with contextlib.suppress(Exception):
            control.update()

    def selected(self):
        return self.fleet.vehicles[self.fleet.active_id]

    def add_photo_card(self, key, session):
        self.photo_images[key] = ft.Image(
            src=self.placeholder,
            width=320,
            height=240,
            fit=ft.BoxFit.CONTAIN,
            semantics_label=t("Fotografía virtual ") + key,
        )
        self.photo_labels[key] = ft.Text(
            t(
                "{key} · SYSID {system_id}\nImagen no disponible · AGL no observada",
                key=key,
                system_id=session.config.system_id,
            ),
            selectable=True,
            size=12,
        )
        self.photo_attributions[key] = ft.Text(size=11, selectable=True)
        self.photo_detail_buttons[key] = ft.TextButton(
            t("Metadatos ") + key,
            disabled=True,
            on_click=lambda e, k=key: self.show_photo_metadata(k),
        )
        self.photo_cards.controls.append(
            ft.Container(
                width=350,
                padding=12,
                border_radius=10,
                bgcolor="#172336",
                content=ft.Column(
                    tight=True,
                    controls=[
                        self.photo_labels[key],
                        self.photo_images[key],
                        self.photo_attributions[key],
                        self.photo_detail_buttons[key],
                    ],
                ),
            )
        )

    def show_photo_metadata(self, key):
        photo = self.photo_data.get(key)
        if photo:
            self.page.show_dialog(
                ft.AlertDialog(
                    title=ft.Text(t("Metadatos de fotografía · ") + key),
                    content=ft.Container(width=650, content=ft.Text(photo.label, selectable=True)),
                    actions=[ft.TextButton(t("Cerrar"), on_click=lambda e: self.page.pop_dialog())],
                )
            )

    def show_view(self, name):
        self.operation_view.visible = name == "operation"
        self.photo_view.visible = name == "photos"
        self.mission_view.visible = name == "mission"
        self.observation_view.visible = name == "observation"
        self.page.update()

    def render_photos(self, reason=None):
        reason = reason or t("Imagen no disponible")
        for key, session in self.fleet.vehicles.items():
            photo = self.photo_data.get(key)
            if photo and photo.system_id != session.config.system_id:
                photo = None
                self.photo_data.pop(key, None)
                reason = t("Conflicto de SYSID con la configuración local")
            self.photo_images[key].src = (
                photo.image_bytes if photo and photo.image_bytes else self.placeholder
            )
            if photo:
                lines = photo.label.splitlines()
                # Identity, data class, observation time and AGL remain visible;
                # the complete provenance and digest have a separate dialog.
                self.photo_labels[key].value = "\n".join([*lines[:3], lines[3].split(" · ")[0]])
            else:
                self.photo_labels[key].value = t(
                    "{key} · SYSID {system_id}\n{reason} · AGL no observada",
                    key=key,
                    system_id=session.config.system_id,
                    reason=reason,
                )
            self.photo_attributions[key].value = (
                photo.attribution if photo and photo.image_bytes else ""
            )
            self.photo_detail_buttons[key].disabled = photo is None

    async def load_photos(self, e=None):
        from pathlib import Path

        self.photo_load_generation += 1
        generation = self.photo_load_generation
        self.photo_data = {}
        self.photo_status.value = t("OFFLINE · leyendo álbum; ninguna fotografía viva")
        self.render_photos(t("Cargando fotografías"))
        try:
            bindings = {key: s.config.system_id for key, s in self.fleet.vehicles.items()}
            data = await asyncio.to_thread(
                read_photo_report, Path(self.photo_path.value or ""), bindings
            )
            if generation != self.photo_load_generation or self.closed:
                return
            # Configuration may have changed while the worker read the album.
            if bindings != {key: s.config.system_id for key, s in self.fleet.vehicles.items()}:
                raise ValueError(t("La configuración local cambió durante la lectura"))
            self.photo_data = data
            self.photo_status.value = t(
                "OFFLINE · {len} capturas importadas · solo integridad local, no telemetría LIVE",
                len=len(data),
            )
            self.render_photos()
        except Exception as exc:
            if generation != self.photo_load_generation or self.closed:
                return
            self.photo_data = {}
            self.photo_status.value = t("Álbum RECHAZADO · ") + str(exc)
            self.render_photos(t("Imagen no disponible: álbum rechazado"))
        if not self.closed:
            self.page.update()

    def show(self, message):
        self.message.value = str(message)
        if not self.closed:
            self.page.update()

    def load_selected(self):
        s = self.selected()
        c = s.config
        self.selector.value = c.vehicle_id
        self.active_title.value = c.name + f" · SYSID {c.system_id}"
        self.transport.value, self.host.value = c.endpoint.transport, c.endpoint.host
        self.remote_port.value, self.local_port.value = (
            str(c.endpoint.port),
            str(c.endpoint.local_port),
        )
        self.sysid.value, self.video.value = str(c.system_id), c.video_source
        self.ceiling_input.value = (
            str(c.validated_ceiling_m) if c.validated_ceiling_m is not None else ""
        )
        self.speed_input.value = str(
            s.manager.requested_speed_mps if s.manager.link else c.requested_speed_mps
        )
        self.waypoints.value = "\n".join(
            f"{p.x:.7f}, {p.y:.7f}, {p.z:g}" for p in s.trajectory.points
        )

    def select(self, e):
        self.select_id(e.control.value)

    def select_id(self, key):
        self.fleet.select(key)
        self.draw.value = False
        self.load_selected()
        self.show(t("Control manual seleccionado: ") + key)

    async def connect(self, e):
        key = self.fleet.active_id
        if key is None:
            raise ValueError(t("Selecciona un vehículo"))
        self.show(t("Conectando ") + key + "…")
        try:
            ok = await asyncio.to_thread(self.fleet.connect, key)
            self.show(
                key
                + (
                    t(" conectado · solo monitorización")
                    if ok
                    else " · " + (self.fleet.vehicles[key].fault or "")
                )
            )
        except Exception as exc:
            self.show(exc)

    async def disconnect(self, e):
        key = self.fleet.active_id
        if key is None:
            raise ValueError(t("Selecciona un vehículo"))
        await asyncio.to_thread(self.fleet.disconnect, key)
        self.show(t("Desconectado ") + key)

    def revoke(self, e):
        s = self.selected()
        s.stop_event.set()
        s.manager.guard.revoke(t("Revocación individual del operador"))
        s.manager._stop_controllers_silently()
        self.show(t("Revocada ") + s.config.vehicle_id)

    def open_auth(self, e):
        s = self.selected()
        key, token = s.config.vehicle_id, s.connection_id
        recovery = s.manager.snapshot().armed is True
        checks = [
            ft.Checkbox(label=label)
            for label in (
                t("El enlace identifica un ArduPilot SITL local y único"),
                t("Ningún Cube Orange, Raspberry, radio o vehículo físico conectado"),
                t("Pre-arm del simulador superado"),
                t("Failsafe GCS del simulador activo"),
                t("Autorizo este vehículo y esta conexión durante 20 minutos")
                if not recovery
                else t("Autorizo RECUPERACIÓN: solo LAND/RTL en este vehículo y conexión"),
            )
        ]
        typed = ft.TextField(label=t("Escribe el SYSID"), on_change=lambda e: None)
        error = ft.Text(color="#fb7185")
        verdict, _ = s.manager.provenance()

        def confirm(e):
            decision = self.fleet.authorize(
                key,
                token,
                [bool(c.value) for c in checks],
                typed.value or "",
                recovery_only=recovery,
            )
            if decision:
                self.page.pop_dialog()
                self.show(key + " · " + decision.reason)
            else:
                error.value = decision.reason
                self.page.update()

        self.page.show_dialog(
            ft.AlertDialog(
                title=ft.Text(t("Autorizar ") + key + f" · SYSID {s.config.system_id}"),
                content=ft.Column(
                    tight=True,
                    width=540,
                    controls=[
                        ft.Text(verdict.status + " · " + "; ".join(verdict.reasons)),
                        *checks,
                        typed,
                        error,
                    ],
                ),
                actions=[
                    ft.TextButton(t("Cancelar"), on_click=lambda e: self.page.pop_dialog()),
                    ft.Button(t("Autorizar"), on_click=confirm),
                ],
            )
        )

    def dispatch(self, kind):
        s = self.selected()  # Capture synchronously, before scheduling a worker.
        if s.config.vehicle_id in self.pending and kind not in ("LAND", "RTL"):
            self.show(s.config.vehicle_id + t(" · espera la confirmación de la orden pendiente"))
            return
        if kind in ("LAND", "RTL"):
            s.stop_event.set()
        elif kind == "TAKEOFF":
            s.stop_event.clear()
        try:
            altitude = float(self.altitude.value) if kind == "TAKEOFF" else 3.0
        except ValueError:
            self.show(t("Altura inválida"))
            return
        self.pending[s.config.vehicle_id] = kind
        self.fleet.log(s.config.vehicle_id, "PENDING", dict(command=kind, altitude=altitude))
        self.page.run_task(
            self.command, kind, s.config.vehicle_id, s.connection_id, altitude, s.trajectory
        )

    async def command(self, kind, key, token, altitude, trajectory):
        s = self.fleet.vehicles[key]
        manager = s.manager
        try:
            if kind == "TAKEOFF" and not math_finite_altitude(altitude):
                raise ValueError(t("Altura 1–10 m requerida"))

            def execute():
                with s.operation_lock:
                    if s.connection_id != token or s.manager is not manager:
                        return False
                    if kind == "TAKEOFF":
                        return manager.arm_and_takeoff_safe(
                            altitude, stop_event=s.stop_event, closing_checker=lambda: self.closed
                        )
                    if kind == "PATH":
                        return manager.set_mode_trajectory(trajectory)
                    if kind == "LAND":
                        return manager.land()
                    if kind == "RTL":
                        return manager.return_to_launch()
                    if kind == "GUIDED":
                        return manager.set_vehicle_mode("GUIDED")
                    if kind == "ARM" and manager.guard.request(cg.ARM):
                        manager.link.vehicle.armed = True
                        return manager._wait(
                            lambda: manager.link.vehicle.armed, 8, s.stop_event.is_set
                        )
                    return False

            ok = await asyncio.to_thread(execute)
            self.show(
                key
                + " · "
                + kind
                + (t(" confirmado / enviado") if ok else " rechazado: " + manager.last_error)
            )
        except Exception as exc:
            self.show(key + " · " + str(exc))
        finally:
            if self.pending.get(key) == kind:
                self.pending.pop(key, None)

    async def apply_speed(self, e):
        s = self.selected()
        token = s.connection_id
        try:
            value = float(self.speed_input.value)
            if not 0.1 <= value <= 5:
                raise ValueError(t("Consigna 0.1–5 m/s"))

            def apply():
                with s.operation_lock:
                    if s.connection_id != token:
                        raise ValueError(t("Conexión sustituida"))
                    s.manager.set_speed(value)

            await asyncio.to_thread(apply)
            s.config = replace(s.config, requested_speed_mps=value)
            self.fleet.save()
            self.show(
                s.config.vehicle_id + t(" · consigna solicitada; comprobar ACK y velocidad medida")
            )
        except Exception as exc:
            self.show(exc)

    def dispatch_manual(self, direction):
        s = self.selected()
        self.page.run_task(self.manual, direction, s.config.vehicle_id, s.connection_id)

    async def manual(self, key, vehicle_id, token):
        s = self.fleet.vehicles[vehicle_id]
        if self.fleet.active_id != vehicle_id or s.connection_id != token:
            return
        if not s.manager.set_mode_infantil():
            self.show(s.manager.last_error)
            return
        controller = s.manager.kb_controller
        controller.set_pressed_keys({key})
        await asyncio.sleep(0.25)
        controller.stop()

    def stop_path(self, e):
        self.selected().manager.stop_active_controller()

    def assign_path(self, e):
        try:
            key = self.fleet.active_id
            if key is None:
                raise ValueError(t("Selecciona un vehículo"))
            points = [
                tuple(float(x.strip()) for x in line.split(","))
                for line in self.waypoints.value.splitlines()
                if line.strip()
            ]
            self.fleet.set_trajectory(key, points)
            self.fleet.save()
            self.show(t("Trayectoria GUIDED asignada a ") + key)
        except Exception as exc:
            self.show(exc)

    def clear_path(self, e):
        self.waypoints.value = ""
        self.assign_path(e)

    def map_click(self, e):
        if not self.draw.value:
            return
        try:
            p = e.coordinates
            points = [(w.x, w.y, w.z) for w in self.selected().trajectory.points]
            points.append((p.latitude, p.longitude, float(self.altitude.value)))
            self.fleet.set_trajectory(self.fleet.active_id, points)
            self.fleet.save()
            self.load_selected()
            self.page.update()
        except Exception as exc:
            self.show(exc)

    def save_config(self, e):
        try:
            s = self.selected()
            if s.busy or (s.manager.link and s.manager.link.is_connected):
                raise ValueError(t("Desconecta este vehículo antes de editar su conexión"))
            config = replace(
                s.config,
                system_id=int(self.sysid.value),
                endpoint=Endpoint(
                    self.transport.value or "tcp",
                    self.host.value,
                    int(self.remote_port.value),
                    int(self.local_port.value),
                ),
                video_source=self.video.value.strip(),
                requested_speed_mps=float(self.speed_input.value),
                validated_ceiling_m=float(self.ceiling_input.value)
                if self.ceiling_input.value.strip()
                else None,
            )
            self.fleet.configure(config)
            self.render_photos()
            self.attach_video(config.vehicle_id, config.video_source)
            self.fleet.save()
            self.load_selected()
            self.show(t("Configuración guardada: ") + config.vehicle_id)
        except Exception as exc:
            self.show(exc)

    def add_vehicle(self, e):
        try:
            i = 1
            while f"drone_{i:02d}" in self.fleet.vehicles:
                i += 1
            config = VehicleConfig(
                f"drone_{i:02d}",
                t("Dron {i}", i=i),
                i,
                Endpoint(port=15759 + i),
                f"sim:drone_{i:02d}",
            )
            self.fleet.add(config)
            self.add_card(config.vehicle_id, self.fleet.vehicles[config.vehicle_id], i - 1)
            self.add_photo_card(config.vehicle_id, self.fleet.vehicles[config.vehicle_id])
            self.selector.options.append(ft.DropdownOption(key=config.vehicle_id, text=config.name))
            self.fleet.save()
            self.select_id(config.vehicle_id)
        except Exception as exc:
            self.show(exc)

    async def load_supervisor(self, e=None):
        if getattr(self, "exchange_reader", None) is not None:
            self.stop_exchange()
        try:
            snapshot = await asyncio.to_thread(read_snapshot_file, self.supervisor_path.value)
            if "observation" in snapshot:
                raise ValueError(
                    t(
                        "Usa el lector independiente de observation.json; esta vista conserva la misión"
                    )
                )
            self.adapter.ingest(snapshot)
            self.mission_import_status.value = t(
                "Snapshot aceptado · integridad estructural comprobada · emisor no autenticado"
            )
            self._mission_render_key = None
            self.render_mission()
            self.show(
                t("Snapshot TFG cargado en solo lectura; el estado operativo local no cambia")
            )
        except Exception as exc:
            self.mission_import_status.value = (
                t("Snapshot RECHAZADO · ") + str(exc) + t(" · se conserva la última vista válida")
            )
            self.page.update()

    def start_exchange(self, e=None):
        try:
            reader = ExchangeReader(self.exchange_path.value)
            self.exchange_reader = reader
            self.exchange_status.value = t(
                "Observando current.json cada 2 s · emisor no autenticado · sin LIVE ni autoridad"
            )
        except ValueError as exc:
            self.exchange_reader = None
            self.exchange_status.value = t("Intercambio RECHAZADO · ") + str(exc)
        self.page.update()

    def stop_exchange(self, e=None):
        self.exchange_reader = None
        self.exchange_status.value = t("Observación detenida · última vista válida conservada")
        if not self.closed:
            self.page.update()

    async def poll_exchange_once(self):
        reader = self.exchange_reader
        if reader is None:
            return
        try:
            result = await asyncio.to_thread(reader.read)
            # A stopped/replaced reader cannot commit its in-flight result.
            if self.closed or reader is not self.exchange_reader:
                return
            if result.document is None:
                return  # unchanged bytes; retain any previous rejection
            self.adapter.ingest(result.document)
            self.exchange_updates += 1
            self.exchange_status.value = t(
                "Intercambio aceptado · actualización {exchange_updates} · {content} · SHA-256 {sha256}\n{access_note} · hash de consistencia, no autentica al productor · NO LIVE",
                exchange_updates=self.exchange_updates,
                content=result.document["exchange"]["content"],
                sha256=result.sha256,
                access_note=result.access_note,
            )
            self.mission_import_status.value = t(
                "Snapshot aceptado desde current.json · solo lectura"
            )
            self._mission_render_key = None
            self.render_mission()
            self.page.update()
        except Exception as exc:
            if not self.closed and reader is self.exchange_reader:
                self.exchange_status.value = (
                    t("Intercambio RECHAZADO · ")
                    + str(exc)[:300]
                    + t(" · se conserva la última vista válida")
                )
                self.page.update()

    async def watch_exchange(self):
        while not self.closed:
            await self.poll_exchange_once()
            await asyncio.sleep(2)

    def start_observation(self, e=None):
        try:
            self.observation_reader = ExchangeReader(
                self.observation_path.value,
                filename="observation.json",
                document_parser=parse_observation,
            )
            self.observation_status.value = t(
                "Observando observation.json cada 0,5 s · fuente externa sin autoridad"
            )
        except ValueError as exc:
            self.observation_reader = None
            self.observation_status.value = t("Observación RECHAZADA · ") + str(exc)
        self.page.update()

    def stop_observation(self, e=None):
        self.observation_reader = None
        self.observation_status.value = t(
            "Lector de observaciones detenido · la última vista caducará por su timestamp"
        )
        if not self.closed:
            self.page.update()

    async def poll_observation_once(self):
        reader = self.observation_reader
        if reader is None:
            return
        try:
            result = await asyncio.to_thread(reader.read)
            if self.closed or reader is not self.observation_reader:
                return
            if result.document is None:
                if (
                    self.observation_accepted_digest == result.sha256
                    and self.observation_status.value.startswith(t("Observación RECHAZADA · "))
                ):
                    self.observation_status.value = t(
                        "Observación sin cambios · archivo idéntico a la última vista válida · sin nueva aceptación"
                    )
                    self.page.update()
                return
            self.observation_adapter.ingest(result.document)
            self.observation_updates += 1
            self.observation_accepted_digest = result.sha256
            self.observation_status.value = t(
                "Observación aceptada · actualización {observation_updates} · hash de consistencia, emisor no autenticado",
                observation_updates=self.observation_updates,
            )
            self._observation_render_key = None
            self.render_observations()
            self.page.update()
        except FileNotFoundError:
            if not self.closed and reader is self.observation_reader:
                self.observation_status.value = (
                    t("Esperando observation.json · aún no publicado")
                    if self.observation_adapter.observation is None
                    else t(
                        "Observación NO DISPONIBLE · archivo ausente · última vista conservada con su antigüedad"
                    )
                )
                self.page.update()
        except Exception as exc:
            if not self.closed and reader is self.observation_reader:
                self.observation_status.value = (
                    t("Observación RECHAZADA · ")
                    + str(exc)[:240]
                    + t(" · última vista válida conservada")
                )
                self.page.update()

    async def watch_observation(self):
        while not self.closed:
            await self.poll_observation_once()
            await asyncio.sleep(0.5)

    def select_observation(self, key):
        self.observation_selected = key
        self._observation_render_key = None
        self.render_observations()
        self.page.update()

    def request_observation_center(self, e=None):
        self.observation_center_pending = True

    async def center_observations(self):
        view = self.observation_adapter.observation_view()
        points = [p for e in view["vehicles"] for p in e["trace"]] if view else []
        if points:
            lat = (min(p["lat"] for p in points) + max(p["lat"] for p in points)) / 2
            lon = (min(p["lon"] for p in points) + max(p["lon"] for p in points)) / 2
            await self.observation_map.move_to(
                destination=fm.MapLatitudeLongitude(lat, lon), zoom=19
            )
            self.observation_center_pending = False
            assert view is not None
            self.observation_centered_run = view["run_id"]
            self.observation_centered_ids = {
                e["vehicle_id"] for e in view["vehicles"] if e["trace"]
            }

    def render_observations(self):
        view = self.observation_adapter.observation_view()
        if view is None:
            return
        key = (
            view["run_id"],
            view["publication_timestamp"],
            int(view["publication_age_s"]),
            self.observation_selected,
            self.adapter.latest_timestamp,
        )
        if key == self._observation_render_key:
            return
        self._observation_render_key = key
        cls = view["source_class"]
        clock = view.get("replay_clock") or {}
        source = {
            "REPLAY": "REPLAY — ARDUPILOT SITL",
            "SYNTHETIC": t("SYNTHETIC — DATOS DE PRUEBA"),
            "LIVE": t("LIVE DECLARADO — EMISOR NO AUTENTICADO"),
        }[cls]
        self.observation_title.value = source + (
            t(" · CADUCADO") if view["stale"] else t(" · recepción de archivos")
        )
        self.observation_title.color = "#94a3b8" if view["stale"] else "#5eead4"
        self.observation_map_legend.value = (
            source
            + (t(" · CADUCADO") if view["stale"] else "")
            + t(
                " · Mapa: Esri World Imagery y proveedores · D1/drone_01, D2/drone_02, R1/rover_01. Trazas muestreadas; gris = posición histórica, no vigente."
            )
        )
        original = (
            clock.get("event_utc")
            or datetime.fromtimestamp(view["publication_timestamp"], UTC).isoformat()
        )
        self.observation_clock.value = t(
            "Vuelo original {original} · velocidad de reproducción {get}×\nÚltima publicación hace {publication_age_s:.1f} s · {value}",
            original=original,
            get=clock.get("speed", t("N/D")),
            publication_age_s=view["publication_age_s"],
            value=t("sin actualizaciones >5 s; datos caducados")
            if view["stale"]
            else t("REPLAY no es LIVE")
            if cls == "REPLAY"
            else t("fuente externa, sin autenticación"),
        )
        ids = [v["vehicle_id"] for v in view["vehicles"]]
        self.observation_selector.options = [
            ft.DropdownOption(
                k,
                text=k
                + f" · SYSID {next(v['sysid'] for v in view['vehicles'] if v['vehicle_id'] == k)}",
            )
            for k in ids
        ]
        if self.observation_selected not in ids:
            self.observation_selected = ids[0]
        self.observation_selector.value = self.observation_selected
        cards = []
        markers = []
        paths = []
        colors = {"drone_01": COLORS[0], "drone_02": COLORS[1], "rover_01": COLORS[2]}
        if not hasattr(self, "observation_widget_cache"):
            self.observation_widget_cache = {}
        for e in view["vehicles"]:
            name = e["vehicle_id"]
            color = colors.get(name, "#94a3b8")
            alt = e["altitudes"]
            widgets = self.observation_widget_cache.setdefault(name, {})
            freshness = (
                t("CADUCADO · valores del último documento")
                if e["stale"]
                else t("Observación recibida, no conexión local")
            )
            position = (
                e["position"]
                if e["field_classes"].get("position") == "OBSERVED" and not e["stale"]
                else None
            )
            historic = position is None
            point = position or (e["trace"][-1] if e["trace"] else None)
            if point:
                short = {"drone_01": "D1", "drone_02": "D2", "rover_01": "R1"}.get(name, name)
                if "marker" not in widgets:
                    widgets["marker"] = fm.Marker(
                        coordinates=fm.MapLatitudeLongitude(point["lat"], point["lon"]),
                        width=34,
                        height=34,
                        content=ft.Container(
                            border_radius=17,
                            alignment=ft.Alignment.CENTER,
                            on_click=lambda _, k=name: self.select_observation(k),
                            content=ft.Text(
                                short or "", size=12, weight=ft.FontWeight.BOLD, color="#09111f"
                            ),
                        ),
                    )
                marker = widgets["marker"]
                marker.coordinates = fm.MapLatitudeLongitude(point["lat"], point["lon"])
                marker.content.bgcolor = "#64748b" if historic else color
                marker.content.tooltip = (
                    name
                    + f" · SYSID {e['sysid']} · "
                    + (t("posición histórica") if historic else t("posición observada en ") + cls)
                )
                markers.append(marker)
            if len(e["trace"]) > 1:
                paths.append(
                    fm.PolylineMarker(
                        coordinates=[
                            fm.MapLatitudeLongitude(p["lat"], p["lon"]) for p in e["trace"]
                        ],
                        color=color,
                        stroke_width=3,
                    )
                )
            armed = t("N/D") if e["armed"] is None else t("SÍ") if e["armed"] else "NO"
            text = (
                t(
                    "{name} · SYSID {sysid} · {state}\n{freshness}\nModo {value} · Armado {armed} · batería {observation_number}\nVelocidad H {observation_number2} · V {observation_number3}\nAMSL {observation_number4} · HOME {observation_number5} · AGL {observation_number6}\n",
                    name=name,
                    sysid=e["sysid"],
                    state=e["state"],
                    freshness=freshness,
                    value=e["mode"] or t("N/D"),
                    armed=armed,
                    observation_number=observation_number(e.get("battery_percent"), "%"),
                    observation_number2=observation_number(e["horizontal_speed_mps"], " m/s"),
                    observation_number3=observation_number(e["vertical_up_mps"], " m/s"),
                    observation_number4=observation_number(alt["msl_m"], " m"),
                    observation_number5=observation_number(alt["relative_home_m"], " m"),
                    observation_number6=observation_number(alt["agl_m"], " m"),
                )
                + (
                    t("Posición {lat:.7f}, {lon:.7f}", lat=position["lat"], lon=position["lon"])
                    if position
                    else t("Posición vigente: N/D")
                )
                + t("\nTraza: {len} posiciones recibidas", len=len(e["trace"]))
            )
            if "card" not in widgets:
                widgets["text"] = ft.Text(size=12, selectable=True)
                widgets["card"] = ft.Container(
                    width=350,
                    padding=10,
                    bgcolor="#172336",
                    border_radius=8,
                    content=ft.Column(
                        tight=True,
                        controls=[
                            ft.TextButton(
                                t("Consultar ") + name,
                                on_click=lambda _, k=name: self.select_observation(k),
                            ),
                            widgets["text"],
                        ],
                    ),
                )
            widgets["text"].value = text
            widgets["text"].color = "#94a3b8" if e["stale"] else color
            cards.append(widgets["card"])
        self.observation_markers.markers, self.observation_paths.polylines = markers, paths
        self.observation_cards.controls = cards
        selected = next(e for e in view["vehicles"] if e["vehicle_id"] == self.observation_selected)
        relation = None
        if (
            self.adapter.source_document
            and self.observation_adapter.source_document
            and self.adapter.mission
        ):
            relation = document_relation(
                self.adapter.source_document, self.observation_adapter.source_document
            )
        record = self.adapter.mission_view()
        self.observation_relation.value = (
            t(
                "Registro histórico {state} · relación {status} · estados de observación independientes",
                state=record["state"],
                status=relation["status"],
            )
            if record and relation
            else t("Sin registro de misión relacionado; observación externa independiente")
        )
        selected_relation = (relation or {}).get("vehicles", {}).get(self.observation_selected, {})
        self.observation_details.value = t(
            "Consulta {vehicle_id} · procedencia {provenance} · COMPID {component}\nÚltima recepción ORIGINAL del vehículo {value} · edad de publicación del dato {publication_age_s:.1f} s\nEstado acreditado por el productor: {task_state} · evento {task_event_id}\nRelación con la misión: {get} · {get2}\nEnlace registrado {link} · errores {errors}\nAterrizaje {value2} · actitud NED/FRD en grados {value3}\nLa misión histórica y la observación del instante son evidencias distintas. El rover puede ser UNKNOWN aunque current.json diga COMPLETED; no se infiere finalización por aterrizar o llegar a la meta.\nLa fecha de publicación no es la fecha del vuelo. No se exporta tiempo individual por campo; no se inventa sincronización ni AGL.",
            vehicle_id=selected["vehicle_id"],
            provenance=selected["provenance"],
            component=selected["component"],
            value=selected["vehicle_event_utc"] or t("sin replay_clock"),
            publication_age_s=selected["publication_age_s"],
            task_state=selected["task_state"],
            task_event_id=selected["task_event_id"],
            get=selected_relation.get("relation", t("sin comparación")),
            get2=selected_relation.get("explanation", t("sin evidencia relacionada")),
            link=selected["link"],
            errors=selected["errors"],
            value2=selected.get("landed_state") or t("N/D"),
            value3=selected["attitude_deg"] if selected["attitude_deg"] is not None else t("N/D"),
        )
        known = {e["vehicle_id"] for e in view["vehicles"] if e["trace"]}
        if markers and (
            view["run_id"] != self.observation_centered_run
            or not known.issubset(getattr(self, "observation_centered_ids", set()))
        ):
            self.observation_center_pending = True

    def render_mission(self):
        view = self.adapter.mission_view()
        if view is None:
            self.mission_title.value = t("Snapshot sin extensión de misión")
            self.mission_basis.value = ""
            self.mission_vehicle_cards.controls = []
            self.mission_timeline.value = ""
            return
        key = (
            view["mission_id"],
            view["execution_id"],
            view["snapshot_timestamp"],
            int(view["age_s"]),
            tuple(
                (v["local_sysid"], v["sysid_conflict"], v["authorization_expired"])
                for v in view["vehicles"]
            ),
        )
        if key == self._mission_render_key:
            return
        self._mission_render_key = key
        self.mission_title.value = (
            f"{t(view['classification'])} · {view['state']} · {view['mission_id']}"
        )
        self.mission_title.color = "#fbbf24" if view["classification"] == "HISTÓRICA" else "#93c5fd"
        verification = view["run_verification"]
        verification_text = (
            t(
                "{status} · {checks} comprobaciones; fallos {failed_checks}",
                status=verification["status"],
                checks=verification["checks"],
                failed_checks=verification["failed_checks"],
            )
            if verification
            else t("sin registro de ejecución")
        )
        self.mission_basis.value = t(
            "Ejecución {value} · versión del plan {plan_version}\nDatos {data_kind} · planificación {planning_data_kind} · antigüedad {age_s:.0f} s · {value2}\nManifiesto SHA-256 {manifest_sha256}\nRetención {hold}\nVerificación declarada por el productor: {verification_text}\nSafeFlight comprueba el documento; no reverifica aquí los archivos del vuelo ni autentica al emisor.\nProcedencia {source}\nDependencias {dependencies}",
            value=view["execution_id"] or t("no iniciada"),
            plan_version=view["plan_version"],
            data_kind=view["data_kind"],
            planning_data_kind=view["planning_data_kind"],
            age_s=view["age_s"],
            value2="OBSOLETO" if view["stale"] else t("reciente, NO LIVE acreditado"),
            manifest_sha256=view["manifest_sha256"],
            hold=view["hold"],
            verification_text=verification_text,
            source=view["source"],
            dependencies=view["dependencies"],
        )
        cards = []
        for vehicle in view["vehicles"]:
            auth = vehicle["authorization"]
            plan = vehicle["plan"]
            conflict = (
                t(
                    "CONFLICTO SYSID: local {local_sysid} / externo {sysid}",
                    local_sysid=vehicle["local_sysid"],
                    sysid=vehicle["sysid"],
                )
                if vehicle["sysid_conflict"]
                else t("Sin conexión local registrada")
                if vehicle["local_sysid"] is None
                else t("Identidad local conservada")
            )
            info = (
                t(
                    "{vehicle_id} · SYSID {sysid} · {state}\nOrigen SYSID {sysid_source} · {conflict}\nRol {role} · {vehicle_class} · origen {source_vehicle_id}\nPlan {id}\nSHA-256 {sha256}\nPerfil {profile}\nEvidencia: {join}\nEstado fuente: {source_status}\nAutorización EXTERNA {status} · firmada {signed}\nVencimiento {value}",
                    vehicle_id=vehicle["vehicle_id"],
                    sysid=vehicle["sysid"],
                    state=vehicle["state"],
                    sysid_source=vehicle["sysid_source"],
                    conflict=conflict,
                    role=vehicle["role"],
                    vehicle_class=vehicle["vehicle_class"],
                    source_vehicle_id=vehicle["source_vehicle_id"],
                    id=plan["id"],
                    sha256=plan["sha256"],
                    profile=plan["profile"],
                    join="; ".join(vehicle["state_basis"]),
                    source_status=vehicle["source_status"],
                    status=auth["status"],
                    signed=auth["signed"],
                    value=auth["valid_until"] or t("sin autorización vigente"),
                )
                + (t(" · VENCIDA") if vehicle["authorization_expired"] else "")
                + t(
                    "\nProblemas {problems}\nSolo informativa: no habilita comandos locales",
                    problems=auth["problems"],
                )
            )
            cards.append(
                ft.Container(
                    width=350,
                    padding=12,
                    bgcolor="#172336",
                    border_radius=10,
                    content=ft.Text(
                        info,
                        selectable=True,
                        size=12,
                        color="#fb7185" if vehicle["sysid_conflict"] else None,
                    ),
                )
            )
        self.mission_vehicle_cards.controls = cards
        self.mission_timeline.value = "\n".join(
            f"{e['at']} · {e['source']} · {e['vehicle_id'] or t('misión')} · {e['kind']} · {e['status']}"
            for e in view["events"]
        )

    async def refresh(self):
        while not self.closed:
            try:
                markers, paths = [], []
                for i, (key, s) in enumerate(self.fleet.vehicles.items()):
                    color = COLORS[i % len(COLORS)]
                    snap = s.manager.snapshot()
                    tc = s.manager.trajectory_controller
                    progress = tc.get_status() if tc else {}
                    armed_text = (
                        "ARM"
                        if snap.armed is True
                        else "DISARM"
                        if snap.armed is False
                        else t("ARMADO DESCONOCIDO")
                    )
                    self.labels[key].value = t(
                        "SYSID {value} · {value2} · {armed_text}\npuntos {get}/{len} · {state}",
                        value=snap.system_id or s.config.system_id,
                        value2=snap.mode or t("SIN ENLACE"),
                        armed_text=armed_text,
                        get=progress.get("current_index", 0),
                        len=len(s.trajectory.points),
                        state=s.manager.guard.state,
                    )
                    live = self.live.get(key)
                    if live is not None:
                        # Also while a synthetic source is shown: it applies the pending pause.
                        await live.poll_once()
                    if (
                        key in self.videos
                    ):  # synthetic source (the card's player, if any, is paused)
                        video = self.videos[key]
                        video_state = video.snapshot()
                        self.labels[key].value += (
                            t("\nVídeo: ") + video_state["status"] + " · " + video_state["source"]
                        )
                        frame = video.display_frame()
                        self.images[key].src = (
                            base64.b64decode(frame) if frame else self.placeholder
                        )
                    elif live is not None:
                        video_state = live.snapshot()
                        reason = " · " + video_state.reason if video_state.reason else ""
                        self.labels[key].value += (
                            t("\nVídeo: ")
                            + video_state.label.upper()
                            + reason
                            + " · "
                            + redact_url(s.config.video_source)
                        )
                    vehicle = s.manager.link.vehicle if s.manager.link else None
                    fresh = (
                        snap.connected
                        and snap.heartbeat_age_s is not None
                        and snap.heartbeat_age_s <= cg.HEARTBEAT_MAX_AGE_S
                        and not s.fault
                    )
                    age = (
                        f"{snap.heartbeat_age_s:.1f}s" if snap.heartbeat_age_s is not None else "—"
                    )
                    alt = vehicle.location.global_relative_frame.alt if vehicle and fresh else None
                    alt_text = f"{alt:.1f}m" if alt is not None else "—"
                    state = progress
                    battery = getattr(vehicle, "battery", None) if vehicle else None
                    level = getattr(battery, "level", None)
                    self.labels[key].value += t(
                        "\nBatería {value} · autonomía N/D · {value2} · último WP {get}",
                        value=str(level) + "%" if level is not None and level >= 0 else t("N/D"),
                        value2="COMPLETADA"
                        if state.get("finished")
                        else "NAVEGANDO"
                        if state.get("is_active")
                        else t("EN ESPERA"),
                        get=state.get("current_index", 0),
                    )
                    self.labels[
                        key
                    ].value += f"\n{t('ENLACE VIGENTE') if fresh else t('SIN TELEMETRÍA VIGENTE')} · ALT {alt_text} · HB {age}"
                    if vehicle and fresh and snap.armed is False:
                        self.labels[key].value += " · PRE-ARM " + (
                            t("LISTO") if vehicle.is_armable else t("NO LISTO")
                        )
                    if vehicle:
                        loc = vehicle.location.global_relative_frame
                        if (
                            vehicle_position(
                                loc.lat, loc.lon, snap.gps_fix, s.manager.gps_position_age_s()
                            )
                            is not None
                        ):
                            markers.append(
                                fm.Marker(
                                    coordinates=fm.MapLatitudeLongitude(loc.lat, loc.lon),
                                    width=130,
                                    height=45,
                                    content=ft.Container(
                                        bgcolor=color,
                                        border_radius=6,
                                        padding=5,
                                        content=ft.Text(
                                            s.config.name,
                                            color="#09111f",
                                            weight=ft.FontWeight.BOLD,
                                        ),
                                    ),
                                )
                            )
                    points = [fm.MapLatitudeLongitude(p.x, p.y) for p in s.trajectory.points]
                    if points:
                        paths.append(
                            fm.PolylineMarker(coordinates=points, color=color, stroke_width=4)
                        )
                self.markers.markers, self.paths.polylines = markers, paths
                for key, external in self.adapter.external.items():
                    position = external["position"]
                    if position:
                        markers.append(
                            fm.Marker(
                                coordinates=fm.MapLatitudeLongitude(
                                    position["lat"], position["lon"]
                                ),
                                width=150,
                                height=35,
                                content=ft.Container(
                                    bgcolor="#94a3b8",
                                    padding=4,
                                    content=ft.Text("TFG " + key, color="#09111f"),
                                ),
                            )
                        )
                    points = [
                        fm.MapLatitudeLongitude(p["lat"], p["lon"]) for p in external["trajectory"]
                    ]
                    if points:
                        paths.append(
                            fm.PolylineMarker(coordinates=points, color="#94a3b8", stroke_width=2)
                        )
                    if key in self.labels:
                        state = self.adapter.external_view(key)
                        if state is None:
                            continue
                        self.labels[key].value += (
                            t("\nTFG EXTERNO · ")
                            + t(state["classification"])
                            + " · "
                            + external["state"]
                            + (t(" · ANTIGUO") if state["stale"] else t(" · solo lectura, no LIVE"))
                        )
                if self.mission_view.visible:
                    self.render_mission()
                if self.observation_view.visible:
                    self.render_observations()
                    if self.observation_center_pending:
                        await self.center_observations()
                s = self.selected()
                stats = s.manager.measured_speed()
                h = stats["horizontal_mps"]
                v = stats["vertical_up_mps"]
                self.speed_status.value = (
                    t("H medida {h:.2f} m/s · V {v:+.2f} m/s", h=h, v=v)
                    if h is not None
                    else t("Velocidad medida: N/D")
                ) + t(
                    " · consigna {requested_speed_mps:g} m/s · {request_state}",
                    requested_speed_mps=s.manager.requested_speed_mps,
                    request_state=stats["request_state"],
                )
                if stats["sustained"]:
                    self.speed_status.value += t(" · EXCESO SOSTENIDO")
                prediction = s.manager.return_forecast(
                    max((p.z for p in s.trajectory.points), default=0), s.config.validated_ceiling_m
                )
                self.return_status.value = (
                    (
                        t(
                            "RTL previsto {relative_target_m:.1f} m HOME · ascenso {climb_m:.1f} m · cota conservadora {conservative_upper_m:.1f} m",
                            relative_target_m=prediction.relative_target_m,
                            climb_m=prediction.climb_m,
                            conservative_upper_m=prediction.conservative_upper_m,
                        )
                        if prediction.known
                        else t("RTL DESCONOCIDO")
                    )
                    + "\n"
                    + prediction.reason
                )
                self.return_status.color = (
                    "#fb7185"
                    if not prediction.compatible or (prediction.climb_m or 0) > 2
                    else "#93c5fd"
                )
                armed = sum(
                    x.manager.snapshot().armed is True for x in self.fleet.vehicles.values()
                )
                self.global_status.value = t(
                    "Flota operativa local: {len} vehículos · {armed} armados · órdenes pendientes: {value}",
                    len=len(self.fleet.vehicles),
                    armed=armed,
                    value=self.pending or t("ninguna"),
                )
                self.status.value = s.manager.guard.status_text() + (
                    "\n" + s.fault if s.fault else ""
                )
                self.connect_button.disabled = s.busy
                self.auth_button.disabled = not bool(s.manager.identity) or s.busy
                authorized = s.manager.guard.state == cg.AUTHORIZED and not (
                    s.manager.guard.session and s.manager.guard.session.recovery_only
                )
                for button in self.normal_buttons:
                    button.disabled = not authorized
                for button in self.emergency_buttons:
                    button.disabled = s.manager.guard.state != cg.AUTHORIZED
                self.page.update()
            except Exception as exc:
                if not self.closed:
                    self.message.value = t("Actualización: ") + str(exc)
            await asyncio.sleep(0.25)

    def close(self, e=None):
        if self.closed:
            return
        self.closed = True
        self.fleet.detach_ui()
        for video in self.videos.values():
            video.close()
        for live in self.live.values():
            live.close()

    async def window_event(self, event):
        if event.type != ft.WindowEventType.CLOSE:
            return
        # A native window close would also end the Python host and its links.
        # Keep the window/host alive while a connected vehicle is armed or its
        # armed state cannot be established. No new authorisation is granted.
        unsafe = any(
            s.manager.link
            and s.manager.link.is_connected
            and s.manager.snapshot().armed is not False
            for s in self.fleet.vehicles.values()
        )
        if unsafe:
            self.fleet.detach_ui()
            self.show(
                t(
                    "Cierre bloqueado: vehículo armado o estado desconocido; enlaces conservados, sesiones revocadas. Autoriza recuperación LAND/RTL."
                )
            )
            return
        self.close()
        # Native players are disposed before the client exits (see LiveVideo.release).
        try:
            await asyncio.gather(*(live.release() for live in self.live.values()))
        finally:
            await self.page.window.destroy()


def math_finite_altitude(value):
    import math

    return math.isfinite(value) and 1 <= value <= 10


def observation_number(value, unit=""):
    return t("N/D") if value is None else f"{value:g}" + unit


def main(page):
    FleetApp(page)
