"""
Small Tkinter viewer for Black Box NFS region files, across games.

Layout:
  File menu      Open region file, Open stream file, Open trough file, Open collision file, Clear
                 stream data, Game (set it before you open a file), Exit
  Settings menu  Road network rotation (0/90/180/270, default 270). It turns
                 the road network nodes only; 270 is what lines them up with
                 the boundaries
  Viewer tab     four layers - Nodes (L5RA traffic nodes), Sections
                 (VisibleSections boundaries and relations), Zones (TrackPath
                 zones and barriers), Troughs (TroughBoundary.bin outlines).
                 "Show" checkboxes turn any combination on. The "Mode" radio
                 buttons pick the ACTIVE layer: it owns the options row below
                 the mode bar and the click selection (a click only picks from
                 the active layer). Layer order (right end of the options row)
                 decides which layer is drawn on top: Raise / Lower move the
                 active layer. Switching mode, layers or order never moves the
                 viewport; only Fit to view and opening a region file do
  Export tab     sections.json (needs the region file and a stream file), zones.json (region file only).
                 The road node export will come here

Sections: yellow polygons (orange with a non-zero elevationHash) labeled with
their letter+number section ID (e.g. "A101"), and their adjacency relations
(magenta lines between section centers) when the selected game's relations
parser succeeds. Click a polygon to inspect its raw fields. Troughs: drivable
areas in green, holes in red.

Group names come from hashes_main.txt through nfs_hash_dictionary.

Pick the game in File > Game before opening a file - see
nfs_region_parser.GAME_PARSERS for what's verified vs. still a hypothesis
per game.

Usage: python3 nfs_region_viewer.py [path/to/file.BUN] [game]
(If no path is given, open one from the File menu. game defaults to None.)
"""
# stream bootstrap: make the shared library folders importable
import pathlib as _pl, sys as _sys
_sys.path[:0] = [str(_pl.Path(__file__).resolve().parents[3] / _d) for _d in ['common', 'region', 'scenery', 'solids_materials', 'gameplay', 'stream/modules/emitters', 'stream/modules/flares', 'stream/modules/lights', 'stream/modules/materials', 'stream/modules/probes', 'stream/modules/races', 'stream/modules/roads', 'stream/modules/sections', 'stream/modules/texture_anim', 'stream/modules/viewers', 'stream/modules/world_anim', 'stream/modules/zones']]

import sys
import json
import colorsys
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from nfs_region_parser import load_region_file, GAME_PARSERS, get_label_functions
from export_sections import build_sections, build_elevation_polys, build_override_names, write_sections_json, unreached_stream_sections, stream_file_problem
from export_zones import build_zones, count_by_type, write_zones_json
from export_road_network import build_road_network, write_road_network_json, summary_lines as road_network_summary
import road_lanes
from nfs_region_common import section_letter as _default_section_letter
from nfs_region_common import format_section_label as _default_format_section_label
from nfs_region_common import section_subsection
from nfs_trackpath import ZONE_TYPES, STREAMER_PREDICTION
from nfs_trough_boundary import load_trough_boundary
from nfs_collision_pack import load_collision_packs, collision_drawables


class RegionViewerApp(tk.Tk):
    def __init__(self, path=None, game='None'):
        super().__init__()
        self.title("NFS Region Viewer")
        self.geometry("1200x800")

        self.world = None
        self.current_path = None
        self.stream_scenery = None
        self.stream_path = None
        self.scale = 1.0
        self.offset_x = 0.0
        self.offset_y = 0.0
        self.selected_id = None
        self.show_relations = tk.BooleanVar(value=True)
        self.show_labels = tk.BooleanVar(value=True)
        self.dim_nondrivable = tk.BooleanVar(value=False)
        self.game = tk.StringVar(value=game if game in GAME_PARSERS else 'None')
        self.active_mode = tk.StringVar(value='sections')   # which layer owns the options row and the clicks
        self.layer_order = ['sections', 'troughs', 'collision', 'zones', 'lanes', 'nodes']   # bottom to top: the last one is drawn on top
        self.info_open = {}   # section info category -> open (True) or collapsed (False), kept between clicks
        self.layer_vars = {                                  # which layers are drawn
            'nodes': tk.BooleanVar(value=False),
            'lanes': tk.BooleanVar(value=False),
            'sections': tk.BooleanVar(value=True),
            'zones': tk.BooleanVar(value=True),
            'troughs': tk.BooleanVar(value=True),
            'collision': tk.BooleanVar(value=False),
        }
        self.road_rotation = tk.StringVar(value='270')
        self.show_road_width = tk.BooleanVar(value=True)
        self.show_lane_centres = tk.BooleanVar(value=True)
        self.show_lane_arrows = tk.BooleanVar(value=True)
        self.show_lane_nodes = tk.BooleanVar(value=True)    # node markers in the lane view (junctions get squares)
        self.show_decision = tk.BooleanVar(value=True)      # dashed centre line on Decision / Intersection segments
        self.show_decision_lanes = tk.BooleanVar(value=False)   # lane strips and arrows on Decision segments
        self.show_notraffic_lanes = tk.BooleanVar(value=False)  # lane strips and arrows on NoTraffic segments
        self.show_lane_labels = tk.BooleanVar(value=False)  # segment:zone labels
        self.show_lane_left = tk.BooleanVar(value=True)
        self.show_lane_right = tk.BooleanVar(value=True)
        self.lane_type_show = {}      # lane type -> BooleanVar, filled by the Lanes > Filter... window
        self.lane_flag_filter = {}    # segment flag bit -> StringVar 'any' / 'hide' / 'only'
        self._flag_hide_mask = 0
        self._flag_only_mask = 0
        self._filter_win = None
        self.selected_lane = None      # (segment index, lane key) picked in the lane view
        self._lane_links = set()       # lanes of other segments that continue the selected lane
        self._legend_win = None       # the Settings > Lane legend window, if open
        self.selected_segment = None   # road segment index picked in the lane view
        self._lane_cache = None        # cache: per segment lane polygons, rebuilt on a new file or rotation
        self.search_var = tk.StringVar()
        self.highlighted_ids = set()
        self.section_letter = _default_section_letter
        self.format_section_label = _default_format_section_label
        self._drag_start = None
        self._dragged = False
        self._redraw_after_id = None
        self._road_chains = None  # cache: list of node-index lists, invalidated on file load
        self._road_cache = None   # cache: rotated chain points, boxes, widths; rebuilt on a new file or rotation
        self._boundary_boxes = {}  # cache: boundary ID -> (min x, min y, max x, max y), cleared on file load
        self._outline_spacing = {}  # cache: id(point list) -> average segment length, cleared on file load
        self.selected_node_index = None
        self._overlap_clusters = None  # cache: {node_index: (rank, cluster_size)}, invalidated on file load
        self.show_zones = tk.BooleanVar(value=True)
        self.show_barriers = tk.BooleanVar(value=True)
        self.show_zone_labels = tk.BooleanVar(value=True)
        self.visible_zone_types = set(ZONE_TYPES)
        self.selected_zones = set()      # zone.offset values under the last click
        self.selected_barriers = set()   # barrier.offset values near the last click
        self.troughs = None              # TroughBoundary from TroughBoundary.bin, or None
        self.trough_path = None
        self.show_trough_labels = tk.BooleanVar(value=False)
        self.show_trough_holes = tk.BooleanVar(value=True)
        self.selected_troughs = set()    # trough indices under the last click
        self.collision_pieces = None     # article boxes from the stream file's collision packs
        self.collision_walls = None      # barrier edges (wall segments) from the same packs
        self.collision_path = None
        self.show_collision_pieces = tk.BooleanVar(value=True)
        self.show_collision_walls = tk.BooleanVar(value=True)
        self.show_collision_grouped_only = tk.BooleanVar(value=False)
        self.selected_collision = None   # ('piece' or 'wall', index in that list)
        self._collision_lines = []       # wall chains: (flat plane coords, has group, wall ids, box)
        self._collision_line_grid = {}   # grid cell -> indexes of the wall chains that touch it
        self._collision_piece_grid = {}  # grid cell -> indexes of the pieces that touch it

        self._build_ui()

        if path:
            self.load_file(path)

    # ---------- UI ----------
    MODES = [('nodes', 'Nodes'), ('lanes', 'Lanes'), ('sections', 'Sections'), ('zones', 'Zones'), ('troughs', 'Troughs'),
             ('collision', 'Collision')]
    MODE_TITLES = {'nodes': 'Node info', 'lanes': 'Lane info', 'sections': 'Section info',
                   'zones': 'Zone info', 'troughs': 'Trough info', 'collision': 'Collision info'}

    def _build_ui(self):
        self._build_menus()

        self.tabs = ttk.Notebook(self)
        self.tabs.pack(side=tk.TOP, fill=tk.BOTH, expand=True)
        viewer_tab = tk.Frame(self.tabs)
        export_tab = tk.Frame(self.tabs)
        self.tabs.add(viewer_tab, text="Viewer")
        self.tabs.add(export_tab, text="Export")

        # Footer first, so the status lines keep their place at the bottom
        footer = tk.Frame(self)
        footer.pack(side=tk.BOTTOM, fill=tk.X)
        self.status_label = tk.Label(footer, text="No file loaded", anchor="w")
        self.status_label.pack(side=tk.TOP, fill=tk.X, padx=6, pady=(2, 0))
        self.stream_status_label = tk.Label(footer, text="No stream file loaded", anchor="w", fg="#888")
        self.stream_status_label.pack(side=tk.TOP, fill=tk.X, padx=6, pady=(0, 0))
        self.trough_status_label = tk.Label(footer, text="No trough file loaded", anchor="w", fg="#888")
        self.trough_status_label.pack(side=tk.TOP, fill=tk.X, padx=6, pady=(0, 0))
        self.collision_status_label = tk.Label(footer, text="No collision file loaded", anchor="w", fg="#888")
        self.collision_status_label.pack(side=tk.TOP, fill=tk.X, padx=6, pady=(0, 0))
        self.perf_label = tk.Label(footer, text="", anchor="e", fg="#888")
        self.perf_label.pack(side=tk.TOP, fill=tk.X, padx=6, pady=(0, 2))

        self._build_viewer_tab(viewer_tab)
        self._build_export_tab(export_tab)
        self._on_mode_change()

    def _build_menus(self):
        menubar = tk.Menu(self, tearoff=False)

        file_menu = tk.Menu(menubar, tearoff=False)
        file_menu.add_command(label="Open region file...", command=self.open_dialog)
        file_menu.add_command(label="Open stream file...", command=self.open_stream_dialog)
        file_menu.add_command(label="Open trough file...", command=self.open_trough_dialog)
        file_menu.add_command(label="Open collision file (stream)...", command=self.open_collision_dialog)
        file_menu.add_separator()
        file_menu.add_command(label="Clear stream data", command=self.clear_stream_data)
        file_menu.add_separator()
        game_menu = tk.Menu(file_menu, tearoff=False)
        for game_name in sorted(GAME_PARSERS.keys()):
            game_menu.add_radiobutton(label=game_name, value=game_name, variable=self.game,
                                       command=self._on_game_change)
        file_menu.add_cascade(label="Game", menu=game_menu)
        file_menu.add_separator()
        file_menu.add_command(label="Exit", command=self.destroy)
        menubar.add_cascade(label="File", menu=file_menu)

        settings_menu = tk.Menu(menubar, tearoff=False)
        rotation_menu = tk.Menu(settings_menu, tearoff=False)
        for degrees in ('0', '90', '180', '270'):
            rotation_menu.add_radiobutton(label=degrees, value=degrees, variable=self.road_rotation,
                                           command=self._on_rotation_change)
        settings_menu.add_cascade(label="Road network rotation", menu=rotation_menu)
        settings_menu.add_command(label="Lane legend...", command=self.open_lane_legend)
        menubar.add_cascade(label="Settings", menu=settings_menu)

        self.config(menu=menubar)

    def _build_viewer_tab(self, parent):
        # Mode bar: the active layer (radio buttons) and which layers are drawn (checkboxes)
        modebar = tk.Frame(parent)
        modebar.pack(side=tk.TOP, fill=tk.X)
        tk.Label(modebar, text="Mode:").pack(side=tk.LEFT, padx=(6, 2), pady=4)
        for key, label in self.MODES:
            tk.Radiobutton(modebar, text=label, value=key, variable=self.active_mode,
                            command=self._on_mode_change).pack(side=tk.LEFT, padx=2)
        tk.Label(modebar, text="     Show:").pack(side=tk.LEFT, padx=(12, 2))
        for key, label in self.MODES:
            tk.Checkbutton(modebar, text=label, variable=self.layer_vars[key],
                            command=self.redraw).pack(side=tk.LEFT, padx=2)
        tk.Button(modebar, text="Fit to view", command=self.fit_to_view).pack(side=tk.RIGHT, padx=6, pady=2)

        # Options row: one frame per mode, only the active one is packed
        self.options_holder = tk.Frame(parent, relief=tk.GROOVE, borderwidth=1)
        self.options_holder.pack(side=tk.TOP, fill=tk.X, padx=4, pady=(0, 2))
        self.mode_options = {key: tk.Frame(self.options_holder) for key, _ in self.MODES}

        order_frame = tk.Frame(self.options_holder)
        order_frame.pack(side=tk.RIGHT)
        self.order_label = tk.Label(order_frame, text="", fg="#555")
        self.order_label.pack(side=tk.LEFT, padx=(0, 6))
        tk.Label(order_frame, text="Layer order:").pack(side=tk.LEFT)
        tk.Button(order_frame, text="Raise", command=lambda: self._move_layer(1)).pack(side=tk.LEFT, padx=(4, 2), pady=1)
        tk.Button(order_frame, text="Lower", command=lambda: self._move_layer(-1)).pack(side=tk.LEFT, padx=(0, 6), pady=1)

        nodes_row = self.mode_options['nodes']
        tk.Checkbutton(nodes_row, text="Show road width", variable=self.show_road_width,
                        command=self.redraw).pack(side=tk.LEFT, padx=8, pady=2)
        self.rotation_label = tk.Label(nodes_row, text="", fg="#555")
        self.rotation_label.pack(side=tk.LEFT, padx=8)

        lanes_row = self.mode_options['lanes']
        tk.Checkbutton(lanes_row, text="Centre lines", variable=self.show_lane_centres,
                        command=self.redraw).pack(side=tk.LEFT, padx=8, pady=2)
        tk.Checkbutton(lanes_row, text="Lane arrows", variable=self.show_lane_arrows,
                        command=self.redraw).pack(side=tk.LEFT, padx=8, pady=2)
        tk.Checkbutton(lanes_row, text="Nodes", variable=self.show_lane_nodes,
                        command=self.redraw).pack(side=tk.LEFT, padx=8, pady=2)
        tk.Checkbutton(lanes_row, text="Decision marks", variable=self.show_decision,
                        command=self.redraw).pack(side=tk.LEFT, padx=8, pady=2)
        tk.Checkbutton(lanes_row, text="Labels", variable=self.show_lane_labels,
                        command=self.redraw).pack(side=tk.LEFT, padx=8, pady=2)
        tk.Checkbutton(lanes_row, text="Decision lanes", variable=self.show_decision_lanes,
                        command=self._connector_toggle).pack(side=tk.LEFT, padx=8, pady=2)
        tk.Checkbutton(lanes_row, text="NoTraffic lanes", variable=self.show_notraffic_lanes,
                        command=self._connector_toggle).pack(side=tk.LEFT, padx=8, pady=2)
        tk.Button(lanes_row, text="Filter...", command=self.open_lane_filters).pack(side=tk.LEFT, padx=8)
        tk.Button(lanes_row, text="Profiles...", command=self.open_profiles_dialog).pack(side=tk.LEFT, padx=8)

        sections_row = self.mode_options['sections']
        tk.Checkbutton(sections_row, text="Show relations", variable=self.show_relations,
                        command=self.redraw).pack(side=tk.LEFT, padx=8, pady=2)
        tk.Checkbutton(sections_row, text="Section labels", variable=self.show_labels,
                        command=self.redraw).pack(side=tk.LEFT, padx=8)
        tk.Checkbutton(sections_row, text="Dim non-drivable", variable=self.dim_nondrivable,
                        command=self.redraw).pack(side=tk.LEFT, padx=8)
        tk.Label(sections_row, text="   Search scenery names:").pack(side=tk.LEFT, padx=(8, 2))
        search_entry = tk.Entry(sections_row, textvariable=self.search_var, width=30)
        search_entry.pack(side=tk.LEFT, padx=(0, 4))
        search_entry.bind("<Return>", lambda e: self._search_scenery())
        tk.Button(sections_row, text="Find", command=self._search_scenery).pack(side=tk.LEFT)
        tk.Button(sections_row, text="Groups...", command=self.open_group_view).pack(side=tk.LEFT, padx=(12, 4))

        zones_row = self.mode_options['zones']
        tk.Checkbutton(zones_row, text="Zone areas", variable=self.show_zones,
                        command=self.redraw).pack(side=tk.LEFT, padx=8, pady=2)
        tk.Checkbutton(zones_row, text="Zone labels", variable=self.show_zone_labels,
                        command=self.redraw).pack(side=tk.LEFT, padx=8)
        tk.Checkbutton(zones_row, text="Barriers", variable=self.show_barriers,
                        command=self.redraw).pack(side=tk.LEFT, padx=8)
        tk.Button(zones_row, text="Zone types...", command=self.open_zone_types_dialog).pack(side=tk.LEFT, padx=8)

        troughs_row = self.mode_options['troughs']
        tk.Checkbutton(troughs_row, text="Trough labels", variable=self.show_trough_labels,
                        command=self.redraw).pack(side=tk.LEFT, padx=8, pady=2)
        tk.Checkbutton(troughs_row, text="Show holes", variable=self.show_trough_holes,
                        command=self.redraw).pack(side=tk.LEFT, padx=8)

        collision_row = self.mode_options['collision']
        tk.Checkbutton(collision_row, text="Pieces (article boxes)", variable=self.show_collision_pieces,
                        command=self.redraw).pack(side=tk.LEFT, padx=8, pady=2)
        tk.Checkbutton(collision_row, text="Walls (barrier edges)", variable=self.show_collision_walls,
                        command=self.redraw).pack(side=tk.LEFT, padx=8)
        tk.Checkbutton(collision_row, text="Only with a group number", variable=self.show_collision_grouped_only,
                        command=self.redraw).pack(side=tk.LEFT, padx=8)

        body = tk.Frame(parent)
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        self.canvas = tk.Canvas(body, bg="black")
        self.canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        info_frame = tk.Frame(body, width=280)
        info_frame.pack(side=tk.RIGHT, fill=tk.Y)
        info_frame.pack_propagate(False)
        self.info_title = tk.Label(info_frame, text="Section info", font=("TkDefaultFont", 11, "bold"))
        self.info_title.pack(anchor="w", padx=8, pady=(8, 0))
        self.info_text = tk.Text(info_frame, wrap="word", state="disabled", height=30)
        self.info_text.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)
        self.info_text.tag_configure("category", font=("TkDefaultFont", 10, "bold"), foreground="#1a4f8a")

        self.canvas.bind("<Configure>", lambda e: self.redraw())
        self.canvas.bind("<ButtonPress-1>", self._on_press)
        self.canvas.bind("<B1-Motion>", self._on_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)
        self.canvas.bind("<MouseWheel>", self._on_wheel)        # Windows / macOS
        self.canvas.bind("<Button-4>", lambda e: self._zoom(e, 1.15))   # Linux scroll up
        self.canvas.bind("<Button-5>", lambda e: self._zoom(e, 1 / 1.15))  # Linux scroll down

    def _build_export_tab(self, parent):
        sections_box = tk.LabelFrame(parent, text="sections.json", padx=10, pady=8)
        sections_box.pack(side=tk.TOP, fill=tk.X, padx=10, pady=(10, 4))
        tk.Label(sections_box, anchor="w", justify=tk.LEFT,
                 text="Drivable-section boundary polygons plus each drivable section's related-section\n"
                      "list, for the runtime streamer. Needs a region file and a stream file.").pack(anchor="w")
        tk.Button(sections_box, text="Export sections.json...",
                   command=self.export_sections_json).pack(anchor="w", pady=(6, 0))

        zones_box = tk.LabelFrame(parent, text="zones.json", padx=10, pady=8)
        zones_box.pack(side=tk.TOP, fill=tk.X, padx=10, pady=4)
        tk.Label(zones_box, anchor="w", justify=tk.LEFT,
                 text="Every TrackPathZone of every type (tunnel, hidden, traffic pattern, no cop spawn,\n"
                      "streamer prediction, ...) as a table for the runtime streamer. Needs a region file.").pack(anchor="w")
        tk.Button(zones_box, text="Export zones.json...",
                   command=self.export_zones_json).pack(anchor="w", pady=(6, 0))

        roads_box = tk.LabelFrame(parent, text="road_network.json", padx=10, pady=8)
        roads_box.pack(side=tk.TOP, fill=tk.X, padx=10, pady=4)
        tk.Label(roads_box, anchor="w", justify=tk.LEFT,
                 text="The road network as parsed: nodes, segments, roads and lane profiles, with no rotation or\n"
                      "transform. The traffic node editor works from this file. Needs a region file.").pack(anchor="w")
        tk.Button(roads_box, text="Export road_network.json...",
                   command=self.export_road_network_json).pack(anchor="w", pady=(6, 0))

    # ---------- Modes and layers ----------
    def _on_mode_change(self):
        """Shows the options row of the active mode and turns that layer on.
        Does not touch the viewport. Clears the old selection so no info from
        another layer stays next to a click in this one."""
        mode = self.active_mode.get()
        for row in self.mode_options.values():
            row.pack_forget()
        self.mode_options[mode].pack(side=tk.LEFT, fill=tk.X)
        self.layer_vars[mode].set(True)
        self.rotation_label.config(text=f"Rotation {self.road_rotation.get()} (Settings > Road network rotation)")
        self.info_title.config(text=self.MODE_TITLES[mode])
        self._update_order_label()
        self.selected_id = None
        self.selected_node_index = None
        self.selected_segment = None
        self.selected_lane = None
        self._lane_links = set()
        self.selected_zones = set()
        self.selected_barriers = set()
        self.selected_troughs = set()
        self.selected_collision = None
        self._show_hint(mode)
        self.redraw()

    def _show_hint(self, mode):
        if mode == 'sections':
            self._show_info(None)
            return
        hints = {
            'nodes': ("No road network in this file." if self.world and not self.world.road_network
                      else "Click a road node to inspect it."),
            'lanes': ("No road network in this file." if self.world and not self.world.road_network
                      else "Click a lane, a node (junctions are squares) or a segment."),
            'zones': "Click a zone or barrier.",
            'troughs': "Click inside a trough outline.",
            'collision': ("Open the stream file with File > Open collision file." if not self.collision_pieces
                          else "Click a wall or a piece. Orange pieces have strips, red walls have a "
                               "group number, cyan walls have none."),
        }
        self.info_text.config(state="normal")
        self.info_text.delete("1.0", tk.END)
        self.info_text.insert(tk.END, hints[mode])
        self.info_text.config(state="disabled")

    def _move_layer(self, step):
        """Moves the active layer up (step 1) or down (step -1) in the draw
        order. The last layer in layer_order is drawn on top. The viewport
        stays where it is."""
        key = self.active_mode.get()
        index = self.layer_order.index(key)
        new_index = index + step
        if 0 <= new_index < len(self.layer_order):
            self.layer_order[index], self.layer_order[new_index] = (
                self.layer_order[new_index], self.layer_order[index])
            self._update_order_label()
            self.redraw()

    def _update_order_label(self):
        names = dict(self.MODES)
        self.order_label.config(text="bottom > top:  " + "  <  ".join(names[k] for k in self.layer_order))

    def _on_rotation_change(self):
        """Rotation turns the road network nodes only, so the other layers and
        the viewport stay where they are."""
        self.rotation_label.config(text=f"Rotation {self.road_rotation.get()} (Settings > Road network rotation)")
        visible = [key for key, var in self.layer_vars.items() if var.get()]
        if visible and set(visible) <= {'nodes', 'lanes'}:
            self.fit_to_view()   # the nodes moved and nothing else shows where
        else:
            self.redraw()

    def _on_game_change(self, event=None):
        if self.current_path:
            self.load_file(self.current_path)

    # ---------- File loading ----------
    def open_dialog(self):
        path = filedialog.askopenfilename(
            title="Open NFS region file",
            filetypes=[("Region bundle", "*.bun *.BUN"), ("All files", "*.*")])
        if path:
            self.load_file(path)

    def load_file(self, path):
        try:
            self.world = load_region_file(path, game=self.game.get())
        except Exception as e:
            messagebox.showerror("Failed to load file", str(e))
            return
        self.section_letter, self.format_section_label = get_label_functions(self.game.get())
        self.current_path = path
        self.selected_id = None
        self.selected_node_index = None
        self._road_chains = None
        self._road_cache = None
        self._lane_cache = None
        self.selected_segment = None
        self.selected_lane = None
        self._lane_links = set()
        self.lane_type_show = {}
        self.lane_flag_filter = {}
        self._flag_hide_mask = self._flag_only_mask = 0
        if self._filter_win is not None and self._filter_win.winfo_exists():
            self._filter_win.destroy()
        self._fill_lane_legend()
        self._boundary_boxes = {}
        self._outline_spacing = {}
        self._overlap_clusters = None
        self.selected_zones = set()
        self.selected_barriers = set()
        self._update_status(path)

        # A region file can itself carry scenery override/group data (a real
        # file we tested had 0 instances but 20000+ overrides) - try pulling
        # that in automatically so it doesn't require a separate manual
        # "Open stream file..." pass on the exact same file. Silently skip
        # if this file has none of that data (or isn't in this chunk format
        # at all) rather than bothering the user with an error for what's a
        # normal, expected case.
        try:
            from nfs_stream_scenery import load_stream_scenery
            auto_loaded = load_stream_scenery(path)
            if auto_loaded.sections or auto_loaded.overrides or auto_loaded.groups:
                if self.stream_scenery is None:
                    self.stream_scenery = auto_loaded
                else:
                    self.stream_scenery.merge(auto_loaded)
                self.stream_status_label.config(text=f"Stream: {self.stream_scenery.summary()}", fg="#000000")
        except Exception:
            pass  # not fatal - this is a bonus, not the primary load path

        self._show_hint(self.active_mode.get())
        self.fit_to_view()

    def open_stream_dialog(self):
        path = filedialog.askopenfilename(
            title="Open NFS stream file (e.g. STREAML5RA)",
            filetypes=[("Stream bundle", "*.bun *.BUN"), ("All files", "*.*")])
        if path:
            self.load_stream_file(path)

    def load_stream_file(self, path):
        try:
            from nfs_stream_scenery import load_stream_scenery
            loaded = load_stream_scenery(path)
        except Exception as e:
            messagebox.showerror("Failed to open stream file", str(e))
            return
        if self.stream_scenery is None:
            self.stream_scenery = loaded
            self.stream_path = path
        else:
            # Merge, don't replace - instances and overrides commonly live in
            # different files (e.g. a region file's overrides vs. a stream
            # file's instances), so loading a second file should combine
            # with the first rather than throw it away.
            self.stream_scenery.merge(loaded)
            self.stream_path = f"{self.stream_path} + {path}"
        self.stream_status_label.config(text=f"Stream: {self.stream_scenery.summary()}", fg="#000000")
        if self.active_mode.get() == 'sections':
            self._show_info(self.world.by_id.get(self.selected_id) if self.world else None)

    def open_trough_dialog(self):
        path = filedialog.askopenfilename(
            title="Open TroughBoundary.bin",
            filetypes=[("Trough boundary", "*.bin *.BIN"), ("All files", "*.*")])
        if path:
            self.load_trough_file(path)

    def load_trough_file(self, path):
        try:
            loaded = load_trough_boundary(path)
        except Exception as e:
            messagebox.showerror("Failed to open trough file", str(e))
            return
        self.troughs = loaded
        self.trough_path = path
        self.selected_troughs = set()
        self.trough_status_label.config(text=f"Troughs: {loaded.summary()}", fg="#000000")
        self.redraw()

    def open_collision_dialog(self):
        path = filedialog.askopenfilename(
            title="Open the stream file with the collision packs (e.g. STREAML5RA)",
            filetypes=[("Stream bundle", "*.bun *.BUN"), ("All files", "*.*")])
        if path:
            self.load_collision_file(path)

    def load_collision_file(self, path):
        try:
            packs = load_collision_packs(path)
            pieces, walls = collision_drawables(packs)
        except Exception as e:
            messagebox.showerror("Failed to read collision packs", str(e))
            return
        self.collision_pieces = pieces
        self.collision_walls = walls
        self.collision_path = path
        self.selected_collision = None
        self._build_collision_index()
        self.collision_status_label.config(
            text=f"Collision: {len(packs)} pack(s), {len(pieces)} piece(s) with strips, "
                 f"{len(walls)} wall(s)", fg="#000000")
        self.layer_vars['collision'].set(True)
        self.redraw()

    def clear_stream_data(self):
        self.stream_scenery = None
        self.stream_path = None
        self.stream_status_label.config(text="No stream file loaded", fg="#888")
        if self.active_mode.get() == 'sections':
            self._show_info(self.world.by_id.get(self.selected_id) if self.world else None)

    def _update_status(self, path):
        w = self.world
        drv = f", {len(w.drivable_section_ids)} drivable (LODOffset={w.lod_offset})" \
            if w.drivable_section_ids or w.lod_offset is not None else ""
        rn = f", road network: {len(w.road_network.nodes)} nodes/{len(w.road_network.segments)} segments" \
            if w.road_network else ", no road network in this file"
        tp = self._track_path_status()
        self.status_label.config(
            text=f"{path.split('/')[-1]}  [{self.game.get()}]  |  {len(w.boundaries)} boundaries, "
                 f"{len(w.relations)} relation records, {len(w.elevation)} elevation triangles{drv}{rn}{tp}")

    # ---------- Coordinate transform ----------
    def fit_to_view(self):
        """Fits the layers that are shown. If none of them has points (for
        example only Zones shown), fits everything that has points."""
        if not self.world:
            return
        visible = [key for key, var in self.layer_vars.items() if var.get()]
        xs, ys = self._extent_points(visible)
        if not xs:
            xs, ys = self._extent_points(['sections', 'nodes', 'troughs'])
        if xs:
            self._fit_extent(min(xs), max(xs), min(ys), max(ys))

    def _extent_points(self, layers):
        xs, ys = [], []
        if 'sections' in layers:
            bxs, bys = self._boundary_points()
            xs += bxs
            ys += bys
        if 'nodes' in layers or 'lanes' in layers:
            rxs, rys = self._road_points()
            xs += rxs
            ys += rys
        if 'troughs' in layers and self.troughs:
            for polygon in self.troughs.polygons:
                xs += [polygon.bbox_min[0], polygon.bbox_max[0]]
                ys += [polygon.bbox_min[1], polygon.bbox_max[1]]
        if 'collision' in layers and self.collision_pieces:
            # game (x, z) goes to the plane of the section boundaries as (z, -x)
            for piece in self.collision_pieces:
                xs += [piece[7], piece[9]]
                ys += [-piece[6], -piece[8]]
        return xs, ys

    def _boundary_points(self):
        xs, ys = [], []
        for b in self.world.boundaries:
            for (x, y) in b.points:
                xs.append(x)
                ys.append(y)
        return xs, ys

    def _rotate_xy(self, x, y):
        """Applies self.road_rotation (0/90/180/270, degrees) to a 2D point.
        Road network world coords (X, world-Z) don't necessarily share the
        same 2D orientation as VisibleSections boundary points - on at least
        one real Carbon file, the road network came out rotated 90 degrees
        relative to the boundaries. Confirmed default going forward: 270 is
        the rotation that actually matches the boundaries for this game -
        still a user-adjustable dial since this can vary by game or file."""
        deg = int(self.road_rotation.get())
        if deg == 90:
            return -y, x
        if deg == 180:
            return -x, -y
        if deg == 270:
            return y, -x
        return x, y

    def _road_points(self):
        rn = self.world.road_network
        if not rn or not rn.nodes:
            return [], []
        pts = [self._rotate_xy(n.position[0], n.position[2]) for n in rn.nodes]
        return [p[0] for p in pts], [p[1] for p in pts]

    def _fit_extent(self, min_x, max_x, min_y, max_y):
        w = max(max_x - min_x, 1.0)
        h = max(max_y - min_y, 1.0)
        cw = max(self.canvas.winfo_width(), 100)
        ch = max(self.canvas.winfo_height(), 100)
        margin = 0.9
        self.scale = min(cw / w, ch / h) * margin
        # Center the world in the canvas. Y is flipped so +Y (game "north")
        # points up on screen instead of down.
        self.offset_x = cw / 2 - self.scale * (min_x + max_x) / 2
        self.offset_y = ch / 2 + self.scale * (min_y + max_y) / 2
        self.redraw()

    def world_to_canvas(self, x, y):
        return (self.offset_x + x * self.scale, self.offset_y - y * self.scale)

    def canvas_to_world(self, cx, cy):
        return ((cx - self.offset_x) / self.scale, (self.offset_y - cy) / self.scale)

    def _visible_world_bounds(self, margin=1.2):
        """World-space rectangle currently visible on the canvas, expanded by
        `margin` (a screen-size fraction, not a fixed distance) so panning a
        little doesn't immediately reveal un-culled empty space. Used to skip
        building canvas items for geometry that's nowhere near the viewport
        on a big level - the expensive part isn't the math, it's the number
        of canvas.create_* calls.

        World-Y is flipped relative to canvas-Y (world_to_canvas does
        offset_y - y*scale), so the two canvas_to_world() calls below don't
        come back in min/max order - min()/max() them explicitly rather than
        assuming which corner maps to which bound."""
        cw = max(self.canvas.winfo_width(), 100)
        ch = max(self.canvas.winfo_height(), 100)
        pad_x = cw * (margin - 1.0) / 2
        pad_y = ch * (margin - 1.0) / 2
        wx0, wy0 = self.canvas_to_world(-pad_x, -pad_y)
        wx1, wy1 = self.canvas_to_world(cw + pad_x, ch + pad_y)
        return (min(wx0, wx1), min(wy0, wy1), max(wx0, wx1), max(wy0, wy1))

    @staticmethod
    def _bbox_intersects(ax0, ay0, ax1, ay1, bx0, by0, bx1, by1):
        return ax0 <= bx1 and ax1 >= bx0 and ay0 <= by1 and ay1 >= by0

    # ---------- Drawing ----------
    def redraw(self):
        started = time.perf_counter()
        self.canvas.delete("all")
        if not self.world:
            return
        draw = {
            'sections': self._redraw_boundaries,
            'troughs': self._redraw_troughs,
            'collision': self._redraw_collision,
            'zones': self._redraw_track_paths,
            'nodes': self._redraw_road_network,
            'lanes': self._redraw_lanes,
        }
        timings = []
        for key in self.layer_order:   # bottom first, so the last layer ends up on top
            if self.layer_vars[key].get():
                layer_started = time.perf_counter()
                draw[key]()
                timings.append(f"{key} {(time.perf_counter() - layer_started) * 1000:.0f}")
        self.perf_label.config(text=f"redraw {(time.perf_counter() - started) * 1000:.0f} ms "
                                    f"({', '.join(timings)}), {len(self.canvas.find_all())} canvas items")

    def _node_half_width(self, rn, node):
        """Half of the node's profile total_width(), or None if this node
        has no usable profile (missing/out-of-range profileIndex, or an
        empty profile) - callers should fall back to a bare line in that
        case rather than fabricate a width."""
        if not rn.profiles:
            return None
        idx = node.profileIndex
        if idx < 0 or idx >= len(rn.profiles):
            return None
        profile = rn.profiles[idx]
        if profile.numZones <= 0:
            return None
        return profile.total_width() / 2.0

    def _draw_road_strip_chain(self, rn, chain, canvas_pts, fill_color="#204060"):
        """Ribbon for a whole chain; see _draw_road_strip_run."""
        half_widths = [self._node_half_width(rn, rn.nodes[i]) for i in chain]
        if all(hw is None for hw in half_widths):
            return
        self._draw_road_strip_run([hw if hw is not None else 0.0 for hw in half_widths],
                                  canvas_pts, fill_color)

    def _draw_road_strip_run(self, half_widths, canvas_pts, fill_color="#204060"):
        """Fills one ribbon polygon along the whole chain, using each node's
        profile half-width offset perpendicular to a central-difference
        tangent at that node - the same idea as the centerline's smoothing,
        so the strip's edges bend through the curve instead of kinking at
        every original node like the old per-segment quads did. A missing
        profile at a node (no usable width there) is treated as 0 rather
        than breaking the whole ribbon, so it pinches rather than vanishes.

        Still an approximation: this is the full lane-envelope width (see
        RoadProfile.total_width's docstring), not lane-accurate, and the two
        long edges plus the two end caps are smoothed together as one
        polygon outline, so the ribbon's ends come out slightly rounded
        rather than perfectly flat - a cosmetic side effect of reusing
        Tkinter's built-in polygon smoothing instead of hand-rolling it."""
        n = len(canvas_pts)
        if n < 2:
            return
        left_pts, right_pts = [], []
        for i in range(n):
            if i == 0:
                tx, ty = canvas_pts[1][0] - canvas_pts[0][0], canvas_pts[1][1] - canvas_pts[0][1]
            elif i == n - 1:
                tx, ty = canvas_pts[-1][0] - canvas_pts[-2][0], canvas_pts[-1][1] - canvas_pts[-2][1]
            else:
                tx, ty = canvas_pts[i + 1][0] - canvas_pts[i - 1][0], canvas_pts[i + 1][1] - canvas_pts[i - 1][1]
            tlen = (tx * tx + ty * ty) ** 0.5
            px, py = (-ty / tlen, tx / tlen) if tlen > 1e-6 else (0.0, 0.0)
            half_c = half_widths[i] * self.scale
            cx, cy = canvas_pts[i]
            left_pts.append((cx + px * half_c, cy + py * half_c))
            right_pts.append((cx - px * half_c, cy - py * half_c))

        coords = []
        for pt in left_pts:
            coords.extend(pt)
        for pt in reversed(right_pts):
            coords.extend(pt)
        smooth = 2 < n <= 300
        self.canvas.create_polygon(coords, fill=fill_color, outline="",
                                    smooth=smooth, splinesteps=8 if smooth else 1)

    def _road_geometry(self, rn):
        """Per file and per rotation, kept between redraws: the rotated plane position of every
        node, and for every chain its points, box, half widths and colours. Without it each
        redraw rotated every node, looked up every profile and mixed every colour again."""
        deg = self.road_rotation.get()
        cache = self._road_cache
        if cache is not None and cache['rn'] is rn and cache['deg'] == deg:
            return cache
        if self._road_chains is None:
            self._road_chains = self._trace_road_chains(rn)
        if self._overlap_clusters is None:
            self._overlap_clusters = self._find_overlap_clusters(rn)
        node_xy = [self._rotate_xy(n.position[0], n.position[2]) for n in rn.nodes]
        chains = []
        for chain in self._road_chains:
            xy = [node_xy[i] for i in chain]
            xs, ys = [p[0] for p in xy], [p[1] for p in xy]
            half = [self._node_half_width(rn, rn.nodes[i]) for i in chain]
            if all(h is None for h in half):
                half = None
            else:
                half = [h if h is not None else 0.0 for h in half]
            # A chain that touches an overlap cluster takes the colour of its highest rank, so a
            # whole overpass ramp reads as elevated and not only its end dot.
            overlap_ts = [self._overlap_clusters[i][0] / (self._overlap_clusters[i][1] - 1)
                          for i in chain if i in self._overlap_clusters and self._overlap_clusters[i][1] > 1]
            if overlap_ts:
                line_color = self._lerp_color("#40a0ff", "#ff6040", max(overlap_ts))
                fill_color = self._lerp_color("#204060", "#803010", max(overlap_ts))
            else:
                line_color, fill_color = "#40c0ff", "#204060"
            chains.append((xy, (min(xs), min(ys), max(xs), max(ys)), half, line_color, fill_color))
        cache = {'rn': rn, 'deg': deg, 'node_xy': node_xy, 'chains': chains}
        self._road_cache = cache
        return cache

    def _trace_road_chains(self, rn):
        """Groups connected road segments into maximal polylines (as lists of
        node indices) so a whole chain can be drawn as one smoothed
        create_line instead of one straight create_line per segment - fewer
        canvas items (helps performance on a big network) and lets Tkinter's
        built-in spline smoothing give the network bézier-like curves without
        needing the (currently undecoded - see nfs_carp_parser.RoadSegment's
        raw endHandle/startHandle bytes) real per-segment Bezier handles.

        Chains break at any node whose degree != 2 (endpoints, intersections,
        branches) so junctions stay sharp rather than getting smoothed across.
        A second pass mops up pure loops (every node on the loop has degree
        2, so the first pass never finds a break point to start from)."""
        n = len(rn.nodes)
        adjacency = [[] for _ in range(n)]
        for si, seg in enumerate(rn.segments):
            a, b = seg.nodeStart, seg.nodeEnd
            if 0 <= a < n and 0 <= b < n:
                adjacency[a].append((b, si))
                adjacency[b].append((a, si))

        visited_segments = set()
        chains = []

        def walk(start, first_neighbor, first_seg):
            chain = [start, first_neighbor]
            visited_segments.add(first_seg)
            cur = first_neighbor
            while len(adjacency[cur]) == 2:
                nxt = next((p for p in adjacency[cur] if p[1] not in visited_segments), None)
                if nxt is None:
                    break
                nb, si = nxt
                visited_segments.add(si)
                chain.append(nb)
                cur = nb
                if cur == chain[0]:
                    break  # closed loop reached back through a branch node
            return chain

        for start in range(n):
            if len(adjacency[start]) == 2:
                continue  # only start chains at endpoints/branches, not mid-chain nodes
            for neighbor, si in adjacency[start]:
                if si not in visited_segments:
                    chains.append(walk(start, neighbor, si))

        for si, seg in enumerate(rn.segments):
            if si in visited_segments:
                continue
            a, b = seg.nodeStart, seg.nodeEnd
            if 0 <= a < n and 0 <= b < n:
                chains.append(walk(a, b, si))  # remainder must be pure loops

        return chains

    # Tuning for overlap-cluster detection - world units, not screen pixels.
    # Real segment lengths/profile widths already seen in this project run a
    # few units to a few thousand, so these are a starting guess, not
    # hex-verified - adjust if real overpasses in your files get missed or
    # if unrelated hillside nodes get flagged.
    _OVERLAP_XZ_TOLERANCE = 6.0   # how close in X/Z counts as "same spot"
    _OVERLAP_Y_MIN_GAP = 2.0      # how far apart in Y counts as "different level"

    def _find_overlap_clusters(self, rn):
        """Finds nodes that sit at nearly the same X/Z position as another
        node but at a clearly different height - i.e. one road passing over
        another (overpass/underpass/bridge deck) rather than the same road
        just climbing a grade (which moves in X/Z as it climbs, not staying
        in place). Grid-bucketed by _OVERLAP_XZ_TOLERANCE so this stays
        roughly linear instead of comparing every node against every other
        node on a big network.

        Returns {node_index: (rank, cluster_size)}, rank 0 = lowest Y in
        that cluster. This is a one-shot greedy grouping (not a full
        transitive closure across chains of nearby nodes) - good enough for
        the common 2-level overpass case this is meant to surface, not a
        rigorous clustering algorithm."""
        from collections import defaultdict
        cell = self._OVERLAP_XZ_TOLERANCE
        positions = [n.position for n in rn.nodes]
        buckets = defaultdict(list)
        for i, (x, _, z) in enumerate(positions):
            buckets[(int(x // cell), int(z // cell))].append(i)

        visited = set()
        result = {}
        for i in range(len(positions)):
            if i in visited:
                continue
            xi, yi, zi = positions[i]
            cx, cz = int(xi // cell), int(zi // cell)
            group = [i]
            for dx in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for j in buckets.get((cx + dx, cz + dz), ()):
                        if j == i or j in visited:
                            continue
                        xj, yj, zj = positions[j]
                        if ((xj - xi) ** 2 + (zj - zi) ** 2 <= cell * cell
                                and abs(yj - yi) >= self._OVERLAP_Y_MIN_GAP):
                            group.append(j)
            if len(group) > 1:
                visited.update(group)
                group.sort(key=lambda idx: positions[idx][1])
                n = len(group)
                for rank, idx in enumerate(group):
                    result[idx] = (rank, n)
        return result

    @staticmethod
    def _lerp_color(c1, c2, t):
        """Linear-interpolate two '#rrggbb' hex colors at t in [0, 1]."""
        t = max(0.0, min(1.0, t))
        r1, g1, b1 = int(c1[1:3], 16), int(c1[3:5], 16), int(c1[5:7], 16)
        r2, g2, b2 = int(c2[1:3], 16), int(c2[3:5], 16), int(c2[5:7], 16)
        r = round(r1 + (r2 - r1) * t)
        g = round(g1 + (g2 - g1) * t)
        b = round(b1 + (b2 - b1) * t)
        return f"#{r:02x}{g:02x}{b:02x}"

    def _redraw_road_network(self):
        rn = self.world.road_network
        if not rn:
            self.canvas.create_text(
                20, 20, anchor="nw", fill="#888",
                text="No road network (CarpWorldGrid) found in this file.")
            return
        geometry = self._road_geometry(rn)
        node_xy = geometry['node_xy']
        vx0, vy0, vx1, vy1 = self._visible_world_bounds()
        show_width = self.show_road_width.get()
        scale, off_x, off_y = self.scale, self.offset_x, self.offset_y

        # Per chain: only the runs of points that are in view (plus the point on each side, so a
        # line still enters and leaves the screen), and no point closer than 2 pixels to the
        # last one. The ribbon uses the same points, so it matches the centre line.
        for xy, (bx0, by0, bx1, by1), half, line_color, fill_color in geometry['chains']:
            if bx1 < vx0 or bx0 > vx1 or by1 < vy0 or by0 > vy1:
                continue  # whole chain is off-screen, skip it entirely
            count = len(xy)
            keep = [False] * count
            for i in range(count - 1):
                ax, ay = xy[i]
                bx, by = xy[i + 1]
                if min(ax, bx) <= vx1 and max(ax, bx) >= vx0 and min(ay, by) <= vy1 and max(ay, by) >= vy0:
                    keep[i] = keep[i + 1] = True
            i = 0
            while i < count:
                if not keep[i]:
                    i += 1
                    continue
                j = i
                while j < count and keep[j]:
                    j += 1
                run = list(range(i, j))   # indexes into the chain
                i = j
                if len(run) < 2:
                    continue
                picked, pts = [], []
                last_x = last_y = None
                for k in run:
                    cx = off_x + xy[k][0] * scale
                    cy = off_y - xy[k][1] * scale
                    if last_x is None or k == run[-1] or abs(cx - last_x) + abs(cy - last_y) >= 2.0:
                        picked.append(k)
                        pts.append((cx, cy))
                        last_x, last_y = cx, cy
                if len(pts) < 2:
                    continue
                if show_width and half is not None:
                    self._draw_road_strip_run([half[k] for k in picked], pts, fill_color)
                flat = [c for pt in pts for c in pt]
                if 2 < len(pts) <= 300:
                    self.canvas.create_line(*flat, fill=line_color, width=2, smooth=True, splinesteps=8)
                else:
                    self.canvas.create_line(*flat, fill=line_color, width=2)

        # Node markers: skip drawing them once there are enough on screen that individual
        # create_oval calls would dominate redraw time - the chain lines already show the
        # network shape at that point. Indices are tracked (not just positions) so the
        # selected node can be found again and always drawn, even past that cap.
        visible = [i for i, (wx, wy) in enumerate(node_xy) if vx0 <= wx <= vx1 and vy0 <= wy <= vy1]
        draw_all = len(visible) <= 2500
        for i in visible:
            overlap = self._overlap_clusters.get(i)
            if not draw_all and i != self.selected_node_index and overlap is None:
                continue  # overlap-cluster nodes stay visible past the cap too - that's the point
            cx, cy = self.world_to_canvas(*node_xy[i])
            selected = (i == self.selected_node_index)
            if selected:
                r, color = 4, "#ffe000"
            elif overlap is not None:
                rank, count = overlap
                # rank 0 (lowest in its cluster) -> cool blue, highest -> warm
                # red/orange, so at any overpass/underpass the color alone
                # says which node is on top without needing to click either.
                t = rank / (count - 1) if count > 1 else 0.0
                r, color = 3, self._lerp_color("#40a0ff", "#ff6040", t)
            else:
                r, color = 2, "#ffffff"
            self.canvas.create_oval(cx - r, cy - r, cx + r, cy + r, fill=color, outline="")

    def _letter_color(self, letter):
        """Deterministic color per section letter, purely to make overlapping/
        adjacent sections visually distinguishable when many are on screen at
        once - not a semantic categorization of any kind."""
        idx = (ord(letter) - ord('A')) % 20
        r, g, b = colorsys.hsv_to_rgb(idx / 20.0, 0.6, 0.95)
        return f"#{int(r * 255):02x}{int(g * 255):02x}{int(b * 255):02x}"

    def _draw_decimated_line(self, run, color, width, tags=()):
        """One canvas line through the plane points of run: no point closer than 2 pixels to the last
        one is kept (the first and last always are)."""
        scale, off_x, off_y = self.scale, self.offset_x, self.offset_y
        out = []
        last_x = last_y = None
        end = len(run) - 1
        for k, (x, y) in enumerate(run):
            cx = off_x + x * scale
            cy = off_y - y * scale
            if last_x is None or k == end or abs(cx - last_x) + abs(cy - last_y) >= 2.0:
                out.append(cx)
                out.append(cy)
                last_x, last_y = cx, cy
        if len(out) >= 4:
            self.canvas.create_line(*out, fill=color, width=width, tags=tags)

    def _draw_outline(self, points, bounds, color, width=1, closed=True, tags=(), box=None):
        """Draws a polygon or polyline outline of plane points, only where it is in view.
        - box (min x, min y, max x, max y) of the outline, when the caller has it: an outline that
          lies fully in view is drawn in one pass without testing its segments.
        - Dense outlines use every Nth point, N chosen so segments stay about 2 pixels long at
          this zoom (at most 32), because shorter ones cannot be seen.
        - Otherwise a segment counts as in view when its box meets the view bounds; runs of such
          segments become one canvas line each, so a long outline that is mostly off screen costs
          about what its visible part does."""
        n = len(points)
        if n < 2:
            return
        vx0, vy0, vx1, vy1 = bounds
        spacing = self._outline_spacing.get(id(points))
        if spacing is None:
            total = 0.0
            for i in range(n - 1):
                total += abs(points[i + 1][0] - points[i][0]) + abs(points[i + 1][1] - points[i][1])
            spacing = self._outline_spacing[id(points)] = max(total / (n - 1), 1e-6)
        step = int(2.0 / (spacing * self.scale)) if spacing * self.scale < 2.0 else 1
        step = max(1, min(step, 32))
        if step > 1 and n // step >= 4:
            points = points[::step]
            n = len(points)
        if box is not None and vx0 <= box[0] and box[2] <= vx1 and vy0 <= box[1] and box[3] <= vy1:
            self._draw_decimated_line(list(points) + [points[0]] if closed else points, color, width, tags)
            return
        segments = n if closed else n - 1
        i = 0
        while i < segments:
            ax, ay = points[i]
            bx, by = points[(i + 1) % n]
            if not (min(ax, bx) <= vx1 and max(ax, bx) >= vx0 and min(ay, by) <= vy1 and max(ay, by) >= vy0):
                i += 1
                continue
            j = i + 1
            while j < segments:
                ax, ay = points[j]
                bx, by = points[(j + 1) % n]
                if not (min(ax, bx) <= vx1 and max(ax, bx) >= vx0 and min(ay, by) <= vy1 and max(ay, by) >= vy0):
                    break
                j += 1
            self._draw_decimated_line([points[k % n] for k in range(i, j + 1)], color, width, tags)
            i = j

    def _boundary_box(self, b):
        box = self._boundary_boxes.get(b.ID)
        if box is None and b.points:
            xs = [p[0] for p in b.points]
            ys = [p[1] for p in b.points]
            box = self._boundary_boxes[b.ID] = (min(xs), min(ys), max(xs), max(ys))
        return box

    def _redraw_boundaries(self):
        vx0, vy0, vx1, vy1 = self._visible_world_bounds()

        if self.show_relations.get():
            for rel in self.world.relations:
                a = self.world.by_id.get(rel.ID)
                if a is None:
                    continue
                if not (vx0 <= a.pos[0] <= vx1 and vy0 <= a.pos[1] <= vy1):
                    continue  # relation lines are only culled by their origin
                              # point - cheap, and a level-spanning relation
                              # line drawn from an off-screen far end is rare
                ax, ay = self.world_to_canvas(*a.pos)
                for other_id in rel.relatedChunkIDs:
                    b = self.world.by_id.get(other_id)
                    if b is None:
                        continue
                    bx, by = self.world_to_canvas(*b.pos)
                    self.canvas.create_line(ax, ay, bx, by, fill="#c04cff", width=1)

        show_labels = self.show_labels.get()
        bounds = (vx0, vy0, vx1, vy1)
        for b in self.world.boundaries:
            box = self._boundary_box(b)
            if box is None or not self._bbox_intersects(*box, vx0, vy0, vx1, vy1):
                continue
            if len(b.points) < 3:
                continue
            selected = (b.ID == self.selected_id)
            highlighted = (b.ID in self.highlighted_ids)
            if selected:
                outline = "#00e0ff"
            elif highlighted:
                outline = "#ff00c8"
            elif b.elevationHash:
                outline = "#ff9020"
            else:
                outline = self._letter_color(self.section_letter(b.ID))
            if self.dim_nondrivable.get() and not selected and self.world.is_drivable(b.ID) is False:
                outline = "#404040"
            width = 3 if (selected or highlighted) else 1
            self._draw_outline(b.points, bounds, outline, width, True, (f"boundary_{b.ID}",), box)
            if show_labels:
                lx, ly = self.world_to_canvas(*b.pos)
                label = f"{self.section_letter(b.ID)}{b.ID}"
                self.canvas.create_text(lx, ly, text=label, fill=outline,
                                         font=("TkDefaultFont", 8),
                                         tags=(f"boundary_{b.ID}",))

    # ---------- Troughs (TroughBoundary.bin) ----------
    _COLLISION_CELL = 128.0   # world units per grid cell of the collision index
    _COLLISION_CHUNK = 40     # wall segments per drawn chain: long outlines are cut so a view only draws what it needs

    def _build_collision_index(self):
        """Joins walls that follow each other (the end of one is the start of the next, same
        instance and group) into chains of at most _COLLISION_CHUNK segments, so one canvas
        line replaces dozens, and puts the chains and the pieces in a grid so a redraw looks
        only at the cells in view. Points are stored in the plane of the other layers,
        (z, -x) of the game coordinates."""
        cell = self._COLLISION_CELL
        walls = self.collision_walls or []
        lines = []
        state = {'coords': None, 'ids': None, 'key': None}

        def flush():
            coords = state['coords']
            if coords is not None and len(coords) >= 4:
                xs, ys = coords[0::2], coords[1::2]
                lines.append((coords, state['key'][2], state['ids'], (min(xs), min(ys), max(xs), max(ys))))

        for wall_id, w in enumerate(walls):
            ax, ay, bx, by = w[4], -w[3], w[6], -w[5]
            key = (w[0], w[1], bool(w[2]))
            coords = state['coords']
            if (coords is not None and key == state['key'] and len(state['ids']) < self._COLLISION_CHUNK
                    and abs(coords[-2] - ax) < 0.05 and abs(coords[-1] - ay) < 0.05):
                coords.extend((bx, by))
                state['ids'].append(wall_id)
            else:
                flush()
                state['coords'], state['ids'], state['key'] = [ax, ay, bx, by], [wall_id], key
        flush()

        line_grid = {}
        for i, line in enumerate(lines):
            x0, y0, x1, y1 = line[3]
            for gx in range(int(x0 // cell), int(x1 // cell) + 1):
                for gy in range(int(y0 // cell), int(y1 // cell) + 1):
                    line_grid.setdefault((gx, gy), []).append(i)
        piece_grid = {}
        for i, piece in enumerate(self.collision_pieces or []):
            x0, y0, x1, y1 = piece[7], -piece[8], piece[9], -piece[6]
            for gx in range(int(x0 // cell), int(x1 // cell) + 1):
                for gy in range(int(y0 // cell), int(y1 // cell) + 1):
                    piece_grid.setdefault((gx, gy), []).append(i)
        self._collision_lines = lines
        self._collision_line_grid = line_grid
        self._collision_piece_grid = piece_grid

    def _collision_candidates(self, grid, x0, y0, x1, y1):
        """Indexes from the grid cells that touch the world rectangle, each once."""
        cell = self._COLLISION_CELL
        gx0, gx1, gy0, gy1 = int(x0 // cell), int(x1 // cell), int(y0 // cell), int(y1 // cell)
        if (gx1 - gx0 + 1) * (gy1 - gy0 + 1) > len(grid):
            keys = [k for k in grid if gx0 <= k[0] <= gx1 and gy0 <= k[1] <= gy1]
        else:
            keys = [(gx, gy) for gx in range(gx0, gx1 + 1) for gy in range(gy0, gy1 + 1)]
        seen = set()
        for key in keys:
            for i in grid.get(key, ()):
                if i not in seen:
                    seen.add(i)
                    yield i

    def _redraw_collision(self):
        """Pieces are the boxes of articles with strips, walls the barrier edges, drawn as chains.
        Only the grid cells in view are looked at, chains smaller than a pixel are skipped, and
        points closer than 2 pixels to the last one are dropped."""
        if not self.collision_pieces and not self.collision_walls:
            return
        vx0, vy0, vx1, vy1 = self._visible_world_bounds()
        grouped_only = self.show_collision_grouped_only.get()
        scale, off_x, off_y = self.scale, self.offset_x, self.offset_y
        if self.show_collision_pieces.get():
            for i in self._collision_candidates(self._collision_piece_grid, vx0, vy0, vx1, vy1):
                piece = self.collision_pieces[i]
                if grouped_only and not piece[2]:
                    continue
                x0, y0, x1, y1 = piece[7], -piece[8], piece[9], -piece[6]
                if (x1 - x0) * scale < 2 and (y1 - y0) * scale < 2:
                    continue
                if not self._bbox_intersects(x0, y0, x1, y1, vx0, vy0, vx1, vy1):
                    continue
                self.canvas.create_rectangle(off_x + x0 * scale, off_y - y0 * scale,
                                              off_x + x1 * scale, off_y - y1 * scale,
                                              outline="#d08020")
        if self.show_collision_walls.get():
            for i in self._collision_candidates(self._collision_line_grid, vx0, vy0, vx1, vy1):
                coords, has_group, _ids, (x0, y0, x1, y1) = self._collision_lines[i]
                if grouped_only and not has_group:
                    continue
                if (x1 - x0) * scale < 1.5 and (y1 - y0) * scale < 1.5:
                    continue
                if not self._bbox_intersects(x0, y0, x1, y1, vx0, vy0, vx1, vy1):
                    continue
                out = []
                last_x = last_y = None
                count = len(coords)
                # Short segments cannot be seen: take every Nth point so they stay about 2 pixels long.
                spacing = max(x1 - x0, y1 - y0) / len(_ids)
                step = 1 if spacing * scale >= 2.0 else max(1, min(int(2.0 / max(spacing * scale, 1e-9)), len(_ids) // 2 or 1))
                indexes = list(range(0, count, 2 * step))
                if indexes[-1] != count - 2:
                    indexes.append(count - 2)
                for k in indexes:
                    cx = off_x + coords[k] * scale
                    cy = off_y - coords[k + 1] * scale
                    if last_x is None or k == count - 2 or abs(cx - last_x) + abs(cy - last_y) >= 2.0:
                        out.append(cx)
                        out.append(cy)
                        last_x, last_y = cx, cy
                if len(out) >= 4:
                    self.canvas.create_line(*out, fill="#ff4040" if has_group else "#30c0ff")
        selected = self.selected_collision
        if selected and selected[0] == 'wall':
            w = self.collision_walls[selected[1]]
            ax, ay = self.world_to_canvas(w[4], -w[3])
            bx, by = self.world_to_canvas(w[6], -w[5])
            self.canvas.create_line(ax, ay, bx, by, fill="#ffffff", width=3)
        elif selected and selected[0] == 'piece':
            p = self.collision_pieces[selected[1]]
            ax, ay = self.world_to_canvas(p[7], -p[8])
            bx, by = self.world_to_canvas(p[9], -p[6])
            self.canvas.create_rectangle(ax, ay, bx, by, outline="#ffffff", width=2)

    def _select_collision_at(self, cx, cy):
        """Picks the nearest wall within 6 pixels, else the smallest piece box under the click."""
        self.selected_collision = None
        if not self.collision_pieces and not self.collision_walls:
            self._show_hint('collision')
            return
        wx, wy = self.canvas_to_world(cx, cy)
        tolerance = 6.0 / self.scale
        grouped_only = self.show_collision_grouped_only.get()
        best = None
        if self.show_collision_walls.get():
            for i in self._collision_candidates(self._collision_line_grid, wx - tolerance, wy - tolerance,
                                                 wx + tolerance, wy + tolerance):
                coords, has_group, ids, (bx0, by0, bx1, by1) = self._collision_lines[i]
                if grouped_only and not has_group:
                    continue
                if bx0 - tolerance > wx or bx1 + tolerance < wx or by0 - tolerance > wy or by1 + tolerance < wy:
                    continue
                for k, wall_id in enumerate(ids):
                    x0, y0, x1, y1 = coords[2 * k], coords[2 * k + 1], coords[2 * k + 2], coords[2 * k + 3]
                    dx, dy = x1 - x0, y1 - y0
                    length_sq = dx * dx + dy * dy
                    t = 0.0 if length_sq == 0 else max(0.0, min(1.0, ((wx - x0) * dx + (wy - y0) * dy) / length_sq))
                    d = ((wx - (x0 + t * dx)) ** 2 + (wy - (y0 + t * dy)) ** 2) ** 0.5
                    if d <= tolerance and (best is None or d < best[0]):
                        best = (d, 'wall', wall_id)
        if best is None and self.show_collision_pieces.get():
            smallest = None
            for i in self._collision_candidates(self._collision_piece_grid, wx, wy, wx, wy):
                piece = self.collision_pieces[i]
                if grouped_only and not piece[2]:
                    continue
                x0, y0, x1, y1 = piece[7], -piece[8], piece[9], -piece[6]
                if x0 <= wx <= x1 and y0 <= wy <= y1:
                    area = (x1 - x0) * (y1 - y0)
                    if smallest is None or area < smallest[0]:
                        smallest = (area, i)
            if smallest:
                best = (0.0, 'piece', smallest[1])
        if best is None:
            self._show_hint('collision')
            return
        kind, index = best[1], best[2]
        self.selected_collision = (kind, index)
        if kind == 'wall':
            w = self.collision_walls[index]
            length = ((w[5] - w[3]) ** 2 + (w[6] - w[4]) ** 2) ** 0.5
            lines = ["Wall (barrier edge)", f"section {w[0]}, instance {w[1]}",
                     f"group number: {w[2] if w[2] else 'none'}",
                     f"from game x,z ({w[3]:.1f}, {w[4]:.1f}) to ({w[5]:.1f}, {w[6]:.1f})",
                     f"length {length:.1f}, height from {w[7]:.1f} to {w[8]:.1f}"]
        else:
            p = self.collision_pieces[index]
            lines = ["Piece (article with strips)", f"section {p[0]}, instance {p[1]}",
                     f"group number: {p[2] if p[2] else 'none'}",
                     f"strips {p[3]}, triangles {p[5]}, edges {p[4]}",
                     f"box game x {p[6]:.1f} .. {p[8]:.1f}, z {p[7]:.1f} .. {p[9]:.1f}"]
        self.info_text.config(state="normal")
        self.info_text.delete("1.0", tk.END)
        self.info_text.insert(tk.END, "\n".join(lines))
        self.info_text.config(state="disabled")

    def _redraw_troughs(self):
        if not self.troughs:
            return
        vx0, vy0, vx1, vy1 = self._visible_world_bounds()
        show_labels = self.show_trough_labels.get()
        show_holes = self.show_trough_holes.get()
        bounds = (vx0, vy0, vx1, vy1)
        for p in self.troughs.polygons:
            if p.is_hole and not show_holes:
                continue
            if not self._bbox_intersects(p.bbox_min[0], p.bbox_min[1], p.bbox_max[0], p.bbox_max[1],
                                          vx0, vy0, vx1, vy1):
                continue
            if len(p.points) < 3:
                continue
            if p.index in self.selected_troughs:
                color, width = "#ffffff", 3
            elif p.is_hole:
                color, width = "#ff6060", 1
            else:
                color, width = "#30d0a0", 1
            self._draw_outline(p.points, bounds, color, width, True, (),
                               (p.bbox_min[0], p.bbox_min[1], p.bbox_max[0], p.bbox_max[1]))
            if show_labels:
                lx, ly = self.world_to_canvas((p.bbox_min[0] + p.bbox_max[0]) / 2,
                                              (p.bbox_min[1] + p.bbox_max[1]) / 2)
                self.canvas.create_text(lx, ly, text=p.name, fill=color, font=("TkDefaultFont", 7))

    def _append_trough_info(self, cx, cy):
        """Writes the troughs under the click to the info panel. A click inside
        a hole of a trough shows that hole. Sets the highlight set before the
        caller redraws. Returns True when something was found."""
        self.selected_troughs = set()
        if not self.troughs:
            return False
        wx, wy = self.canvas_to_world(cx, cy)
        lines = []
        for p in self.troughs.polygons:
            if p.is_hole:
                continue
            if not (p.bbox_min[0] <= wx <= p.bbox_max[0] and p.bbox_min[1] <= wy <= p.bbox_max[1]):
                continue
            if not _point_in_polygon(wx, wy, p.points):
                continue
            self.selected_troughs.add(p.index)
            line = f"{p.name} (#{p.index}, {len(p.points)} points)"
            for hole in self.troughs.holes_of(p):
                if _point_in_polygon(wx, wy, hole.points):
                    self.selected_troughs.add(hole.index)
                    line += f"\n    inside hole {hole.name} (#{hole.index})"
            lines.append(line)
        self.info_text.config(state="normal")
        self.info_text.delete("1.0", tk.END)
        if lines:
            self.info_text.insert(tk.END, f"troughs here ({len(lines)}):\n" + "\n".join(lines))
        elif not self.troughs.polygons:
            self.info_text.insert(tk.END, "No trough file loaded.")
        else:
            self.info_text.insert(tk.END, "No trough at this point.")
        self.info_text.config(state="disabled")
        return bool(lines)

    # ---------- Track path zones and barriers ----------
    def _track_path_status(self):
        """Status-bar text for the track path layer. Also prints two file
        checks to the console: how many zones sit inside a boundary polygon
        (a check that zones and boundaries share one plane), and how many
        STREAMER_PREDICTION data[0]/data[1] values match a boundary ID."""
        tp = self.world.track_paths
        if not tp:
            return ", no track paths in this file"
        w = self.world
        inside = 0
        for z in tp.zones:
            x, y = z.position
            for b in w.boundaries:
                if (b.boundsMin[0] <= x <= b.boundsMax[0] and b.boundsMin[1] <= y <= b.boundsMax[1]
                        and _point_in_polygon(x, y, b.points)):
                    inside += 1
                    break
        streamers = [z for z in tp.zones if z.type == STREAMER_PREDICTION]
        slots = [v for z in streamers for v in z.data[:2] if v]
        matched = sum(1 for v in slots if v in w.by_id)
        tail_zero = sum(1 for z in streamers if z.data[2] == 0 and z.data[3] == 0)
        print(f"[track paths] {len(tp.zones)} zones, {len(tp.barriers)} barriers; "
              f"{inside}/{len(tp.zones)} zone positions inside a boundary")
        print(f"[track paths] STREAMER_PREDICTION: {len(streamers)} zones, "
              f"{matched}/{len(slots)} data[0..1] values match a boundary ID, "
              f"{tail_zero}/{len(streamers)} have data[2]==data[3]==0")
        return (f", track paths: {len(tp.zones)} zones ({inside} inside a boundary)"
                f"/{len(tp.barriers)} barriers")

    def _zone_color(self, type_id):
        hue = (type_id % 15) / 15.0
        r, g, b = colorsys.hsv_to_rgb(hue, 0.85, 1.0)
        return f"#{int(r * 255):02x}{int(g * 255):02x}{int(b * 255):02x}"

    def _redraw_track_paths(self):
        tp = self.world.track_paths
        if not tp:
            return
        vx0, vy0, vx1, vy1 = self._visible_world_bounds()
        show_labels = self.show_zone_labels.get()

        if self.show_zones.get():
            for z in tp.zones:
                if z.type not in self.visible_zone_types:
                    continue
                if not self._bbox_intersects(z.bbox_min[0], z.bbox_min[1], z.bbox_max[0], z.bbox_max[1],
                                              vx0, vy0, vx1, vy1):
                    continue
                selected = z.offset in self.selected_zones
                color = "#ffffff" if selected else self._zone_color(z.type)
                width = 3 if selected else 2
                if z.num_points >= 3:
                    self._draw_outline(z.points, (vx0, vy0, vx1, vy1), color, width, True)
                elif z.num_points == 2:
                    a = self.world_to_canvas(*z.points[0])
                    b = self.world_to_canvas(*z.points[1])
                    self.canvas.create_line(*a, *b, fill=color, width=width)
                else:
                    cx, cy = self.world_to_canvas(*z.position)
                    self.canvas.create_oval(cx - 4, cy - 4, cx + 4, cy + 4, outline=color, width=width)
                if show_labels:
                    lx, ly = self.world_to_canvas(*z.position)
                    self.canvas.create_text(lx, ly, text=z.type_name, fill=color,
                                             font=("TkDefaultFont", 7))

        if self.show_barriers.get():
            for br in tp.barriers:
                if not self._bbox_intersects(min(br.p0[0], br.p1[0]), min(br.p0[1], br.p1[1]),
                                              max(br.p0[0], br.p1[0]), max(br.p0[1], br.p1[1]),
                                              vx0, vy0, vx1, vy1):
                    continue
                a = self.world_to_canvas(*br.p0)
                b = self.world_to_canvas(*br.p1)
                if br.offset in self.selected_barriers:
                    color, width = "#ffffff", 4
                elif br.group_hash:
                    color, width = "#ff5050", 2      # group hash set: event-gated barrier
                else:
                    color, width = "#a0a0a0", 2      # static barrier
                dash = () if br.enabled else (4, 3)  # dashed: disabled in the file
                self.canvas.create_line(*a, *b, fill=color, width=width, dash=dash)

    def _distance_to_segment_px(self, px, py, a, b):
        ax, ay = a
        bx, by = b
        dx, dy = bx - ax, by - ay
        length2 = dx * dx + dy * dy
        t = 0.0 if length2 < 1e-9 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length2))
        qx, qy = ax + t * dx, ay + t * dy
        return ((px - qx) ** 2 + (py - qy) ** 2) ** 0.5

    def _zone_info_lines(self, z):
        lines = [
            f"zone @0x{z.offset:X}: {z.type_name} ({z.type})",
            f"    elevation: {z.elevation:.2f}",
            f"    position: ({z.position[0]:.2f}, {z.position[1]:.2f})  "
            f"direction: ({z.direction[0]:.2f}, {z.direction[1]:.2f})",
            f"    bbox: ({z.bbox_min[0]:.1f}, {z.bbox_min[1]:.1f}) .. ({z.bbox_max[0]:.1f}, {z.bbox_max[1]:.1f})",
            f"    zone_source={z.zone_source} cached_index={z.cached_index} visit_info={z.visit_info}",
            f"    data: {list(z.data)}  points: {z.num_points}",
        ]
        if z.type == STREAMER_PREDICTION:
            for i in (0, 1):
                v = z.data[i]
                if not v:
                    continue
                note = "" if v in self.world.by_id else "  [not in this file]"
                lines.append(f"    data[{i}] = section {self.format_section_label(v)}{note}")
        return lines

    def _select_zone_at(self, cx, cy):
        """Click handler for the Zones mode. Shows the zones under the click
        and the barriers near it."""
        self.info_text.config(state="normal")
        self.info_text.delete("1.0", tk.END)
        self.info_text.config(state="disabled")
        if not self._append_track_path_info(cx, cy, standalone=True):
            self.info_text.config(state="normal")
            self.info_text.insert(tk.END, "No zone or barrier at this point." if self.world.track_paths
                                  else "No track path data in this file.")
            self.info_text.config(state="disabled")
        self.redraw()

    def _append_track_path_info(self, cx, cy, standalone=False):
        """Appends the zones under the click and the barriers near it to the
        info panel, below the section info. Sets the highlight sets before
        the caller redraws."""
        tp = self.world.track_paths
        if not tp:
            return False
        wx, wy = self.canvas_to_world(cx, cy)
        lines = []
        if self.show_zones.get():
            hit_zones = [z for z in tp.zones if z.type in self.visible_zone_types and z.contains(wx, wy)]
            self.selected_zones = {z.offset for z in hit_zones}
            if hit_zones:
                lines.append("")
                lines.append(f"track path zones here ({len(hit_zones)}):")
                for z in hit_zones:
                    lines.extend(self._zone_info_lines(z))
        if self.show_barriers.get():
            hit_barriers = []
            for i, br in enumerate(tp.barriers):
                a = self.world_to_canvas(*br.p0)
                b = self.world_to_canvas(*br.p1)
                if self._distance_to_segment_px(cx, cy, a, b) <= 6:
                    hit_barriers.append((i, br))
            self.selected_barriers = {br.offset for _, br in hit_barriers}
            if hit_barriers:
                lines.append("")
                lines.append(f"track path barriers near click ({len(hit_barriers)}):")
                for i, br in hit_barriers[:10]:
                    name = br.group_name()
                    group = "none (static)" if not br.group_hash else \
                        f"0x{br.group_hash:08X}" + (f" ({name})" if name else "")
                    lines.append(f"barrier #{i} @0x{br.offset:X}")
                    lines.append(f"    enabled={br.enabled} player_barrier={br.player_barrier} "
                                 f"left_handed={br.left_handed}")
                    lines.append(f"    group: {group}")
                if len(hit_barriers) > 10:
                    lines.append(f"...and {len(hit_barriers) - 10} more")
        if lines:
            text = "\n".join(lines)
            self.info_text.config(state="normal")
            self.info_text.insert(tk.END, text.lstrip("\n") if standalone else "\n" + text)
            self.info_text.config(state="disabled")
        return bool(lines)

    def open_zone_types_dialog(self):
        if not self.world or not self.world.track_paths:
            messagebox.showinfo("Zone types", "No track path zones in the loaded file.")
            return
        counts = {}
        for z in self.world.track_paths.zones:
            counts[z.type] = counts.get(z.type, 0) + 1
        win = tk.Toplevel(self)
        win.title("Zone types")
        variables = {}

        def apply():
            self.visible_zone_types = {t for t, v in variables.items() if v.get()}
            self.redraw()

        def set_all(value):
            for v in variables.values():
                v.set(value)
            apply()

        for type_id in sorted(set(ZONE_TYPES) | set(counts)):
            name = ZONE_TYPES.get(type_id, f"UNKNOWN_{type_id}")
            var = tk.BooleanVar(value=type_id in self.visible_zone_types)
            variables[type_id] = var
            tk.Checkbutton(win, text=f"{name} ({counts.get(type_id, 0)})", variable=var,
                            fg=self._zone_color(type_id), command=apply).pack(anchor="w", padx=8)
        row = tk.Frame(win)
        row.pack(fill=tk.X, padx=8, pady=6)
        tk.Button(row, text="All", command=lambda: set_all(True)).pack(side=tk.LEFT, padx=2)
        tk.Button(row, text="None", command=lambda: set_all(False)).pack(side=tk.LEFT, padx=2)

    # ---------- Scenery search ----------
    def _search_scenery(self):
        if self.stream_scenery is None:
            messagebox.showinfo("Search", "Open a stream file first - there's no scenery data loaded yet.")
            return
        needle = self.search_var.get().strip().lower()
        if not needle:
            return

        hits = []
        for section_number, section in self.stream_scenery.sections.items():
            for inst in section.instances:
                name = section.name_for(inst)
                if name and needle in name.lower():
                    hits.append((section_number, inst.instance_number, name))
        hits.sort()

        self.info_text.config(state="normal")
        self.info_text.delete("1.0", tk.END)
        if not hits:
            self.info_text.insert(tk.END, f"No scenery instance names containing {needle!r} found.")
        else:
            # One entry per section, not per instance (a section can have many
            # matching instances with the same name) - and split into two
            # groups, since the two mean very different things: "in this
            # file" you can click and jump to; "not in this file" means that
            # section's geometry/instance data is real, it's just in a
            # different file (region file vs stream file, or a neighboring
            # region file) than whatever's currently loaded.
            by_section = {}
            for section_number, instance_number, name in hits:
                by_section.setdefault(section_number, name)  # first name seen per section

            in_file = sorted(s for s in by_section if self.world is not None and s in self.world.by_id)
            not_in_file = sorted(s for s in by_section if s not in in_file)

            self.info_text.insert(tk.END, f"{len(hits)} instance match(es) in {len(by_section)} "
                                           f"section(s) for {needle!r}\n\n")

            if in_file:
                self.info_text.insert(tk.END, f"In this file - click to jump ({len(in_file)}):\n")
                for section_number in in_file:
                    label = self.format_section_label(section_number)
                    tag = f"search_{section_number}"
                    self.info_text.insert(tk.END, f"  {label}: {by_section[section_number]}\n", (tag,))
                    self.info_text.tag_configure(tag, foreground="#40c0ff", underline=True)
                    self.info_text.tag_bind(tag, "<Button-1>",
                                             lambda e, sn=section_number: self._jump_to_section(sn))
                self.info_text.insert(tk.END, "\n")

            if not_in_file:
                self.info_text.insert(
                    tk.END,
                    f"Not in this file ({len(not_in_file)}) - real sections, just not loaded here "
                    f"(different region/stream file):\n")
                shown_cap = 30
                for section_number in not_in_file[:shown_cap]:
                    label = self.format_section_label(section_number) if self.world else str(section_number)
                    self.info_text.insert(tk.END, f"  {label}: {by_section[section_number]}\n")
                if len(not_in_file) > shown_cap:
                    self.info_text.insert(tk.END, f"  ...and {len(not_in_file) - shown_cap} more\n")
        self.info_text.config(state="disabled")

    def _jump_to_section(self, section_number):
        b = self.world.by_id.get(section_number) if self.world else None
        if b is None:
            return
        self.selected_id = section_number
        self.redraw()
        self._show_info(b)

    def open_group_view(self):
        if self.stream_scenery is None:
            messagebox.showinfo("Groups", "Open a stream/region file first - no group data loaded yet.")
            return

        win = tk.Toplevel(self)
        win.title(f"Groups ({len(self.stream_scenery.groups)})")
        win.geometry("460x520")

        columns = ("key", "overrides", "sections")
        tree = ttk.Treeview(win, columns=columns, show="headings", height=10)
        tree.heading("key", text="Key")
        tree.heading("overrides", text="Overrides")
        tree.heading("sections", text="Sections")
        tree.column("key", width=220)
        tree.column("overrides", width=80, anchor=tk.CENTER)
        tree.column("sections", width=80, anchor=tk.CENTER)
        tree.pack(side=tk.TOP, fill=tk.X)
        vsb = ttk.Scrollbar(win, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        overrides = self.stream_scenery.overrides
        group_sections = {}
        for g in self.stream_scenery.groups:
            group_sections[id(g)] = sorted({overrides[idx].section_number
                                             for idx in g.override_indices if idx < len(overrides)})

        # Most-spread-out groups first - the ones actually worth looking at
        # for a "how does this pattern span the world" question.
        groups_sorted = sorted(self.stream_scenery.groups, key=lambda g: len(group_sections[id(g)]), reverse=True)
        for i, g in enumerate(groups_sorted):
            secs = group_sections[id(g)]
            tree.insert("", tk.END, iid=str(i), values=(g.display_key(), len(g.override_indices), len(secs)))

        detail = tk.Text(win, wrap="word", state="disabled")
        detail.pack(side=tk.BOTTOM, fill=tk.BOTH, expand=True)

        def on_select(_event):
            sel = tree.selection()
            if not sel:
                return
            g = groups_sorted[int(sel[0])]
            self.highlighted_ids = set(group_sections[id(g)])
            self.redraw()

            # Group this group's own overrides by section, so each section
            # heads its own block of the actual objects in it - not just a
            # flat list of section numbers.
            by_section = {}
            for idx in g.override_indices:
                if idx < len(overrides):
                    by_section.setdefault(overrides[idx].section_number, []).append(overrides[idx])

            detail.config(state="normal")
            detail.delete("1.0", tk.END)
            detail.insert(tk.END, f"{g.display_key()} - {len(by_section)} section(s), "
                                   f"{len(g.override_indices)} override(s)\n\n")

            for section_number in sorted(by_section):
                has_boundary = self.world is not None and section_number in self.world.by_id
                if self.world is not None:
                    short = f"{self.section_letter(section_number)}{section_subsection(section_number)}"
                else:
                    short = str(section_number)
                header = f"{short} ({section_number})"

                if has_boundary:
                    tag = f"grouptree_{section_number}"
                    detail.insert(tk.END, header + "\n", (tag,))
                    detail.tag_configure(tag, foreground="#40c0ff", underline=True)
                    detail.tag_bind(tag, "<Button-1>", lambda e, sn=section_number: self._jump_to_section(sn))
                else:
                    detail.insert(tk.END, header + "  [no boundary in this file]\n")

                stream_section = self.stream_scenery.sections.get(section_number)
                for ov in by_section[section_number]:
                    name = None
                    if stream_section is not None and 0 <= ov.instance_number < len(stream_section.instances):
                        name = stream_section.name_for(stream_section.instances[ov.instance_number])
                    object_label = name or f"instance #{ov.instance_number} (no instance data loaded)"
                    detail.insert(tk.END, f"  {object_label}\n")
                    detail.insert(tk.END, f"    Group membership: {g.display_key()}\n")
                detail.insert(tk.END, "\n")

            detail.config(state="disabled")

        tree.bind("<<TreeviewSelect>>", on_select)

        def on_close():
            self.highlighted_ids = set()
            self.redraw()
            win.destroy()

        win.protocol("WM_DELETE_WINDOW", on_close)

    # ---------- Interaction ----------
    def _on_press(self, event):
        self._drag_start = (event.x, event.y)
        self._dragged = False

    def _on_drag(self, event):
        if self._drag_start is None:
            return
        dx = event.x - self._drag_start[0]
        dy = event.y - self._drag_start[1]
        if abs(dx) > 2 or abs(dy) > 2:
            self._dragged = True
        self.offset_x += dx
        self.offset_y += dy
        self._drag_start = (event.x, event.y)
        # Sliding existing canvas items is far cheaper than deleting and
        # recreating everything per mouse-move on a big level - a real
        # redraw() (which also re-culls to the new viewport) is scheduled
        # after interaction settles instead of on every event.
        self.canvas.move("all", dx, dy)
        self._schedule_redraw()

    def _on_release(self, event):
        if not self._dragged:
            self._select_at(event.x, event.y)
        self._drag_start = None

    def _on_wheel(self, event):
        factor = 1.15 if event.delta > 0 else 1 / 1.15
        self._zoom(event, factor)

    def _zoom(self, event, factor):
        if not self.world:
            return
        self.scale *= factor
        # Rescale existing items about the cursor instead of recomputing
        # every point - keeps the point under the cursor fixed exactly like
        # the old per-item recompute did, just without rebuilding anything.
        self.canvas.scale("all", event.x, event.y, factor, factor)
        self.offset_x = event.x + (self.offset_x - event.x) * factor
        self.offset_y = event.y + (self.offset_y - event.y) * factor
        self._schedule_redraw()

    def _schedule_redraw(self, delay_ms=150):
        """Debounced full redraw: move()/scale() keep the view visually
        correct instantly, but only a real redraw() re-culls to the new
        viewport and restores fixed-pixel details (node dot radius, line
        width) that canvas.scale() would otherwise drift away from over
        repeated zooms. Runs once interaction pauses, not on every event."""
        if self._redraw_after_id is not None:
            self.after_cancel(self._redraw_after_id)
        self._redraw_after_id = self.after(delay_ms, self._debounced_redraw)

    def _debounced_redraw(self):
        self._redraw_after_id = None
        self.redraw()

    def _select_at(self, cx, cy):
        """A click only picks from the active mode's layer."""
        if not self.world:
            return
        mode = self.active_mode.get()
        self.selected_zones = set()
        self.selected_barriers = set()
        self.selected_troughs = set()
        if mode == 'nodes':
            node_idx = self._node_at_canvas(cx, cy)
            self.selected_node_index = node_idx
            self.selected_id = None
            if node_idx is not None:
                self._show_node_info(node_idx)
            else:
                self._show_hint('nodes')
        elif mode == 'lanes':
            self.selected_id = None
            self.selected_node_index = None
            self.selected_lane = None
            self._lane_links = set()
            self.selected_segment = None
            node_idx = self._node_at_canvas(cx, cy) if self.show_lane_nodes.get() else None
            lane = None if node_idx is not None else self._lane_at_canvas(cx, cy)
            if node_idx is not None:
                self.selected_node_index = node_idx
                self._show_node_info(node_idx)
            elif lane is not None:
                self._select_lane(*lane)
            else:
                self.selected_segment = self._segment_at_canvas(cx, cy)
                if self.selected_segment is not None:
                    self._show_segment_info(self.selected_segment)
                else:
                    self._show_hint('lanes')
        elif mode == 'zones':
            self.selected_id = None
            self.selected_node_index = None
            self._select_zone_at(cx, cy)
            return   # _select_zone_at redraws
        elif mode == 'troughs':
            self.selected_id = None
            self.selected_node_index = None
            self._append_trough_info(cx, cy)
        elif mode == 'collision':
            self.selected_id = None
            self.selected_node_index = None
            self._select_collision_at(cx, cy)
        else:
            wx, wy = self.canvas_to_world(cx, cy)
            hit = None
            for b in self.world.boundaries:
                if _point_in_polygon(wx, wy, b.points):
                    hit = b
                    break
            self.selected_node_index = None
            self.selected_id = hit.ID if hit else None
            self._show_info(hit)
        self.redraw()

    def _node_at_canvas(self, cx, cy, tolerance=8):
        """Nearest road node within `tolerance` screen pixels of a click, or
        None. A pixel tolerance (not a world-space one) so clicking a node
        stays about as forgiving at any zoom level."""
        rn = self.world.road_network
        if not rn or not rn.nodes:
            return None
        best_idx, best_dist2 = None, tolerance * tolerance
        for i, n in enumerate(rn.nodes):
            nx, ny = self.world_to_canvas(*self._rotate_xy(n.position[0], n.position[2]))
            d2 = (nx - cx) ** 2 + (ny - cy) ** 2
            if d2 <= best_dist2:
                best_idx, best_dist2 = i, d2
        return best_idx

    def _show_node_info(self, node_index):
        rn = self.world.road_network
        node = rn.nodes[node_index]
        if self._overlap_clusters is None:  # in case this fires before a redraw ever computed it
            self._overlap_clusters = self._find_overlap_clusters(rn)
        lines = [
            f"Road node #{node_index}  (index field: {node.index})",
            f"position: ({node.position[0]:.2f}, {node.position[1]:.2f}, {node.position[2]:.2f})",
            f"profileIndex: {node.profileIndex}",
            f"numSegments: {node.numSegments}",
        ]
        overlap = self._overlap_clusters.get(node_index)
        if overlap is not None:
            rank, count = overlap
            level = "lowest" if rank == 0 else "highest" if rank == count - 1 else f"level {rank}"
            lines.append(f"overlaps {count - 1} other node(s) at nearly the same X/Z, "
                         f"different height ({level} of {count})")
        connected = [(si, seg) for si, seg in enumerate(rn.segments)
                     if seg.nodeStart == node_index or seg.nodeEnd == node_index]
        lines.append("")
        if len(connected) >= 3:
            decision = sum(1 for _si, seg in connected if int(seg.flags) & road_lanes.FLAG_DECISION)
            intersection = sum(1 for _si, seg in connected if int(seg.flags) & road_lanes.FLAG_INTERSECTION)
            lines.append(f"junction: {len(connected)} segments, {decision} Decision, {intersection} Intersection")
        lines.append(f"connected segments ({len(connected)}):")
        if connected:
            for si, seg in connected:
                other = seg.nodeEnd if seg.nodeStart == node_index else seg.nodeStart
                lines.append(f"    segment #{si} -> node #{other}  (length={seg.length})")
                names = road_lanes.segment_flag_names(int(seg.flags) & 0xffff)
                if names:
                    lines.append(f"        flags: [{', '.join(names)}]")
                if 0 <= seg.roadID < len(rn.roads):
                    road = rn.roads[seg.roadID]
                    lines.append(f"        road #{seg.roadID}: scale={road.scale}  "
                                 f"length={road.length}  shortcut={road.shortcut}  "
                                 f"minWidth={road.minWidth}  speechID={road.speechID}")
                elif not rn.roads:
                    lines.append(f"        road #{seg.roadID}: no RNrd data loaded for this file")
                else:
                    lines.append(f"        road #{seg.roadID}: out of range (0..{len(rn.roads) - 1})")
        else:
            lines.append("    (none)")

        lines.append("")
        idx = node.profileIndex
        if not rn.profiles:
            lines.append("profile: no RNpf data loaded for this file")
        elif idx < 0 or idx >= len(rn.profiles):
            lines.append(f"profile: profileIndex {idx} out of range (0..{len(rn.profiles) - 1})")
        else:
            profile = rn.profiles[idx]
            lines.append(f"profile #{idx}: numZones={profile.numZones}  "
                         f"middleZone={profile.middleZone}  "
                         f"total_width={profile.total_width():.2f}")
            lines.append("lanes:")
            for i in range(profile.numZones):
                lines.append(f"    [{i}] type={profile.lane_type(i)}  "
                             f"width={profile.lane_width(i):.2f}  "
                             f"offset={profile.lane_offset(i):.2f}")

        self.info_text.config(state="normal")
        self.info_text.delete("1.0", tk.END)
        self.info_text.insert(tk.END, "\n".join(lines))
        self.info_text.config(state="disabled")

    # ---------- Lane view ----------
    def _lane_geometry(self, rn):
        """Per file and per rotation, kept between redraws. For every segment: its centre line in
        the rotated plane (sampled along the curve when the segment is Curved), a box, the half
        width and one dict per lane (key, type, side, direction, polygon ring, lane centre path).
        Also the rotated node positions, node -> segments, and the junction nodes (3 or more
        segments). The right side of the centre line is (ty, -tx) of its direction in that plane;
        lane offsets are positive to the right (see road_lanes.py)."""
        deg = self.road_rotation.get()
        cache = self._lane_cache
        if cache is not None and cache['rn'] is rn and cache['deg'] == deg:
            return cache
        entries = []
        node_count = len(rn.nodes)
        for si, seg in enumerate(rn.segments):
            if not (0 <= int(seg.nodeStart) < node_count and 0 <= int(seg.nodeEnd) < node_count):
                continue
            pts = [self._rotate_xy(p[0], p[2]) for p in road_lanes.segment_curve(rn, seg, 10)]
            n = len(pts)
            total = sum(((pts[i + 1][0] - pts[i][0]) ** 2 + (pts[i + 1][1] - pts[i][1]) ** 2) ** 0.5
                        for i in range(n - 1))
            if total < 1e-6:
                continue
            tangents, last = [], (1.0, 0.0)
            for i in range(n):
                p0, p1 = pts[max(0, i - 1)], pts[min(n - 1, i + 1)]
                dx, dy = p1[0] - p0[0], p1[1] - p0[1]
                length = (dx * dx + dy * dy) ** 0.5
                last = (dx / length, dy / length) if length > 1e-9 else last
                tangents.append(last)
            rights = [(ty, -tx) for tx, ty in tangents]
            lanes, half = [], 0.0
            for strip in road_lanes.segment_strips(rn, seg):
                oa, ob, wa, wb = strip['a_offset'], strip['b_offset'], strip['a_width'], strip['b_width']
                left_edge, right_edge, centre = [], [], []
                for i, (p, r) in enumerate(zip(pts, rights)):
                    t = i / (n - 1)
                    off = oa + (ob - oa) * t
                    w = max(0.05, wa + (wb - wa) * t) / 2.0
                    half = max(half, abs(off) + w)
                    left_edge.append((p[0] + r[0] * (off - w), p[1] + r[1] * (off - w)))
                    right_edge.append((p[0] + r[0] * (off + w), p[1] + r[1] * (off + w)))
                    centre.append((p[0] + r[0] * off, p[1] + r[1] * off))
                ring = left_edge + right_edge[::-1]
                lanes.append({'key': strip['key'], 'type': strip['type'], 'side': strip['side'],
                              'forward': strip['direction'] == 'forward',
                              'ring': tuple(c for point in ring for c in point), 'path': centre,
                              'half': max(0.05, (wa + wb) / 4.0)})
            xs, ys = [p[0] for p in pts], [p[1] for p in pts]
            box = (min(xs) - half, min(ys) - half, max(xs) + half, max(ys) + half)
            entries.append((si, pts, box, half, lanes, total))
        node_map = road_lanes.node_segment_map(rn)
        junctions = {node for node, segs in node_map.items() if len(segs) >= 3}
        decision_nodes = {node for node in junctions
                          if any(int(rn.segments[s].flags) & road_lanes.FLAG_DECISION for s in node_map[node])}
        cache = {'rn': rn, 'deg': deg, 'entries': entries, 'node_map': node_map,
                 'junctions': junctions, 'decision_nodes': decision_nodes,
                 'node_xy': [self._rotate_xy(nd.position[0], nd.position[2]) for nd in rn.nodes]}
        self._lane_cache = cache
        return cache

    LANE_POLYGON_LIMIT = 12000   # past this many strips on screen, only centre lines are drawn
    LANE_LABEL_LIMIT = 600       # segment:zone labels only when at most this many lanes are on screen

    def _lane_visible(self, lane):
        """Lane filter (Lanes > Filter...): side and lane type."""
        if lane['side'] == 'left' and not self.show_lane_left.get():
            return False
        if lane['side'] == 'right' and not self.show_lane_right.get():
            return False
        var = self.lane_type_show.get(lane['type'])
        return var.get() if var is not None else True

    def _segment_passes(self, seg):
        """Segment flag filter: no flag set to 'hide', and at least one 'only' flag when any is set."""
        flags = int(seg.flags) & 0xffff
        if flags & self._flag_hide_mask:
            return False
        return not self._flag_only_mask or bool(flags & self._flag_only_mask)

    def _hidden_lane_flags(self):
        """Segment flags whose lanes are switched off (Lanes row: Decision lanes, NoTraffic lanes).
        Like build_corridors, which does not export Decision or NoTraffic segments by default."""
        mask = 0
        if not self.show_decision_lanes.get():
            mask |= road_lanes.FLAG_DECISION
        if not self.show_notraffic_lanes.get():
            mask |= road_lanes.FLAG_NO_TRAFFIC
        return mask

    def _connector_toggle(self):
        rn = self.world.road_network if self.world else None
        if self.selected_lane is not None and rn is not None:
            if int(rn.segments[self.selected_lane[0]].flags) & self._hidden_lane_flags():
                self.selected_lane = None
                self._lane_links = set()
                self.selected_segment = None
                self._show_hint('lanes')
        self.redraw()

    def _draw_lane_arrows(self, flat, forward, color):
        """Arrows along a lane path given as flat canvas coordinates: about one per 90 pixels."""
        pts = list(zip(flat[0::2], flat[1::2]))
        lengths = [((pts[i + 1][0] - pts[i][0]) ** 2 + (pts[i + 1][1] - pts[i][1]) ** 2) ** 0.5
                   for i in range(len(pts) - 1)]
        total = sum(lengths)
        if total < 30:
            return
        count = max(1, int(total // 90))
        for j in range(count):
            target, acc = (j + 0.5) * total / count, 0.0
            for i, d in enumerate(lengths):
                if d <= 1e-9:
                    continue
                if acc + d >= target or i == len(lengths) - 1:
                    t = (target - acc) / d if d > 1e-9 else 0.0
                    x = pts[i][0] + (pts[i + 1][0] - pts[i][0]) * t
                    y = pts[i][1] + (pts[i + 1][1] - pts[i][1]) * t
                    ux, uy = (pts[i + 1][0] - pts[i][0]) / d, (pts[i + 1][1] - pts[i][1]) / d
                    break
                acc += d
            else:
                continue
            if not forward:
                ux, uy = -ux, -uy
            self.canvas.create_line(x - ux * 8, y - uy * 8, x + ux * 8, y + uy * 8,
                                     fill=color, arrow=tk.LAST, arrowshape=(7, 8, 3))

    def _redraw_lanes(self):
        rn = self.world.road_network
        if not rn or not rn.segments:
            self.canvas.create_text(20, 20, anchor="nw", fill="#888",
                                     text="No road network (CarpWorldGrid) found in this file.")
            return
        geo = self._lane_geometry(rn)
        vx0, vy0, vx1, vy1 = self._visible_world_bounds()
        visible = [e for e in geo['entries']
                   if not (e[2][2] < vx0 or e[2][0] > vx1 or e[2][3] < vy0 or e[2][1] > vy1)
                   and self._segment_passes(rn.segments[e[0]])]
        strips = sum(len(e[4]) for e in visible)
        scale, off_x, off_y = self.scale, self.offset_x, self.offset_y
        draw_strips = strips <= self.LANE_POLYGON_LIMIT and scale * 4.0 >= 1.0   # a 4 m lane is >= 1 px wide
        arrows_on = draw_strips and self.show_lane_arrows.get()
        labels_on = draw_strips and self.show_lane_labels.get() and strips <= self.LANE_LABEL_LIMIT
        selected, links = self.selected_lane, self._lane_links
        hidden_flags = self._hidden_lane_flags()

        def to_canvas(points):
            flat = []
            for x, y in points:
                flat += [off_x + x * scale, off_y - y * scale]
            return flat

        for si, pts, _box, _half, lanes, total in visible:
            flags = int(rn.segments[si].flags) & 0xffff
            lanes_on = not (flags & hidden_flags)   # Decision / NoTraffic lanes only when their toggle is on
            if draw_strips and lanes_on:
                for lane in lanes:
                    if not self._lane_visible(lane):
                        continue
                    c = lane['ring']
                    flat = []
                    for k in range(0, len(c), 2):
                        flat += [off_x + c[k] * scale, off_y - c[k + 1] * scale]
                    ident = (si, lane['key'])
                    if ident == selected:
                        outline, width = "#ffe000", 2
                    elif ident in links:
                        outline, width = "#40e0d0", 2
                    else:
                        outline, width = "", 1
                    self.canvas.create_polygon(*flat, fill=road_lanes.lane_type_color(lane['type']),
                                                outline=outline, width=width)
            if si == self.selected_segment and selected is None:
                self.canvas.create_line(*to_canvas(pts), fill="#ffe000", width=3)
            elif self.show_lane_centres.get() or not draw_strips:
                self.canvas.create_line(*to_canvas(pts), fill="#1c3550" if draw_strips else "#40c0ff", width=1)
            if self.show_decision.get() and flags & (road_lanes.FLAG_DECISION | road_lanes.FLAG_INTERSECTION):
                self.canvas.create_line(*to_canvas(pts), dash=(6, 4), width=2,
                                         fill="#ff9a1f" if flags & road_lanes.FLAG_DECISION else "#d85cff")
            if lanes_on and (arrows_on or labels_on) and total * scale >= 30:
                for lane in lanes:
                    if not self._lane_visible(lane):
                        continue
                    if arrows_on:
                        traffic = lane['type'] == road_lanes.TRAFFIC_LANE_TYPE
                        self._draw_lane_arrows(to_canvas(lane['path']), lane['forward'],
                                                "#f4fbff" if traffic else "#1b2a36")
                    if labels_on and total * scale >= 60:
                        mx, my = lane['path'][len(lane['path']) // 2]
                        self.canvas.create_text(off_x + mx * scale, off_y - my * scale, fill="#ffe9a8",
                                                 font=("TkDefaultFont", 7), text=f"{si}:{lane['key']}")

        if self.show_lane_nodes.get():
            node_xy, junctions, decision_nodes = geo['node_xy'], geo['junctions'], geo['decision_nodes']
            ends = set()
            if selected is not None:
                seg = rn.segments[selected[0]]
                ends = {int(seg.nodeStart), int(seg.nodeEnd)}
            near = [i for i, (wx, wy) in enumerate(node_xy) if vx0 <= wx <= vx1 and vy0 <= wy <= vy1]
            draw_all = len(near) <= 2500
            for i in near:
                is_junction = i in junctions
                if not draw_all and not is_junction and i != self.selected_node_index and i not in ends:
                    continue
                cx, cy = off_x + node_xy[i][0] * scale, off_y - node_xy[i][1] * scale
                if i == self.selected_node_index:
                    self.canvas.create_oval(cx - 5, cy - 5, cx + 5, cy + 5, fill="#ffe000", outline="#0b1620")
                elif is_junction:
                    color = "#ff9a1f" if i in decision_nodes else "#7fe0ff"
                    self.canvas.create_rectangle(cx - 4, cy - 4, cx + 4, cy + 4, fill=color, outline="#0b1620")
                else:
                    self.canvas.create_oval(cx - 2, cy - 2, cx + 2, cy + 2, fill="#ffffff", outline="#0b1620")
                if i in ends and i != self.selected_node_index:
                    self.canvas.create_oval(cx - 7, cy - 7, cx + 7, cy + 7, outline="#ffe000", width=2)

    def _lane_at_canvas(self, cx, cy):
        """(segment, lane key) of the lane nearest a click, or None. A lane is hit when the click
        is within its half width, at least 6 pixels; the nearest lane centre path wins."""
        rn = self.world.road_network
        if not rn or not rn.segments:
            return None
        wx, wy = self.canvas_to_world(cx, cy)
        best, best_dist = None, None
        for si, _pts, box, half, lanes, _total in self._lane_geometry(rn)['entries']:
            margin = max(8.0, half * self.scale) / self.scale
            if wx < box[0] - margin or wx > box[2] + margin or wy < box[1] - margin or wy > box[3] + margin:
                continue
            if not self._segment_passes(rn.segments[si]) or int(rn.segments[si].flags) & self._hidden_lane_flags():
                continue
            for lane in lanes:
                if not self._lane_visible(lane):
                    continue
                canvas_pts = [self.world_to_canvas(*p) for p in lane['path']]
                d = min(self._distance_to_segment_px(cx, cy, canvas_pts[i], canvas_pts[i + 1])
                        for i in range(len(canvas_pts) - 1))
                if d <= max(6.0, lane['half'] * self.scale) and (best_dist is None or d < best_dist):
                    best, best_dist = (si, lane['key']), d
        return best

    def _select_lane(self, segment_index, key):
        rn = self.world.road_network
        self.selected_lane = (segment_index, key)
        self.selected_segment = segment_index
        found = road_lanes.lane_continuations(rn, segment_index, key, self._lane_geometry(rn)['node_map'],
                                              self._hidden_lane_flags())
        self._lane_links = {(other, k) for other, k, _node in found}
        lines = road_lanes.describe_strip(rn, segment_index, key)
        lines += ["", "continues (same profile zone at the shared node):"]
        lines += [f"    segment #{other} lane {k}  via node #{node}" for other, k, node in found] or ["    (none)"]
        self.info_text.config(state="normal")
        self.info_text.delete("1.0", tk.END)
        self.info_text.insert(tk.END, "\n".join(lines))
        self.info_text.config(state="disabled")

    def _segment_at_canvas(self, cx, cy):
        """Nearest road segment (centre line) under a click, or None. The tolerance is 8 pixels or
        the half width of the segment, whichever is larger. Segments hidden by the flag filter are skipped."""
        rn = self.world.road_network
        if not rn or not rn.segments:
            return None
        wx, wy = self.canvas_to_world(cx, cy)
        best, best_dist = None, None
        for si, pts, box, half, _lanes, _total in self._lane_geometry(rn)['entries']:
            tol = max(8.0, half * self.scale)
            margin = tol / self.scale
            if wx < box[0] - margin or wx > box[2] + margin or wy < box[1] - margin or wy > box[3] + margin:
                continue
            if not self._segment_passes(rn.segments[si]):
                continue
            canvas_pts = [self.world_to_canvas(*p) for p in pts]
            d = min(self._distance_to_segment_px(cx, cy, canvas_pts[i], canvas_pts[i + 1])
                    for i in range(len(canvas_pts) - 1))
            if d <= tol and (best_dist is None or d < best_dist):
                best, best_dist = si, d
        return best

    def _apply_lane_filters(self, *_):
        hide = only = 0
        for bit, var in self.lane_flag_filter.items():
            if var.get() == 'hide':
                hide |= 1 << bit
            elif var.get() == 'only':
                only |= 1 << bit
        self._flag_hide_mask, self._flag_only_mask = hide, only
        self.redraw()

    def _reset_lane_filters(self):
        for var in self.lane_type_show.values():
            var.set(True)
        for var in self.lane_flag_filter.values():
            var.set('any')
        self.show_lane_left.set(True)
        self.show_lane_right.set(True)
        self._apply_lane_filters()

    def open_lane_filters(self):
        """Lanes > Filter...: hide lane types or sides, hide or isolate segments by flag."""
        if self._filter_win is not None and self._filter_win.winfo_exists():
            self._filter_win.lift()
            return
        rn = self.world.road_network if self.world else None
        used = road_lanes.lane_types_used(rn) if rn and rn.profiles else {}
        win = tk.Toplevel(self)
        win.title("Lane filters")
        win.geometry("380x640")
        self._filter_win = win
        body = tk.Frame(win)
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=10, pady=8)
        bold = ("TkDefaultFont", 10, "bold")
        tk.Label(body, text="Lane types (profile zones)", anchor="w", font=bold).pack(fill=tk.X)
        for lane_type in sorted(used):
            var = self.lane_type_show.setdefault(lane_type, tk.BooleanVar(value=True))
            row = tk.Frame(body)
            row.pack(fill=tk.X)
            tk.Frame(row, width=14, height=14, bg=road_lanes.lane_type_color(lane_type)).pack(side=tk.LEFT)
            label = f"type {lane_type}  -  {used[lane_type]}" + ("  (traffic)" if lane_type == road_lanes.TRAFFIC_LANE_TYPE else "")
            tk.Checkbutton(row, text=label, variable=var, command=self.redraw).pack(side=tk.LEFT, padx=6)
        tk.Label(body, text="\nSide", anchor="w", font=bold).pack(fill=tk.X)
        side_row = tk.Frame(body)
        side_row.pack(fill=tk.X)
        tk.Checkbutton(side_row, text="Left", variable=self.show_lane_left, command=self.redraw).pack(side=tk.LEFT)
        tk.Checkbutton(side_row, text="Right", variable=self.show_lane_right, command=self.redraw).pack(side=tk.LEFT, padx=8)
        tk.Label(body, text="\nSegment flags: any / hide / only", anchor="w", font=bold).pack(fill=tk.X)
        for bit, name in enumerate(road_lanes.SEGMENT_FLAG_NAMES):
            var = self.lane_flag_filter.setdefault(bit, tk.StringVar(value='any'))
            row = tk.Frame(body)
            row.pack(fill=tk.X)
            tk.Label(row, text=name, width=26, anchor="w").pack(side=tk.LEFT)
            tk.OptionMenu(row, var, 'any', 'hide', 'only', command=self._apply_lane_filters).pack(side=tk.LEFT)
        tk.Button(body, text="Show all", command=self._reset_lane_filters).pack(anchor="w", pady=8)

    def open_lane_legend(self):
        """Settings > Lane legend: a small window with the colour of each lane type."""
        if self._legend_win is not None and self._legend_win.winfo_exists():
            self._legend_win.lift()
            return
        win = tk.Toplevel(self)
        win.title("Lane legend")
        win.geometry("340x520")
        self._legend_win = win
        self._legend_body = tk.Frame(win)
        self._legend_body.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=10, pady=8)
        self._fill_lane_legend()

    def _fill_lane_legend(self):
        win = self._legend_win
        if win is None or not win.winfo_exists():
            return
        for child in self._legend_body.winfo_children():
            child.destroy()
        rn = self.world.road_network if self.world else None
        used = road_lanes.lane_types_used(rn) if rn and rn.profiles else {}
        title = "Lane types in this file (profile zones)" if used else "Lane types (no road network loaded)"
        tk.Label(self._legend_body, text=title, anchor="w", font=("TkDefaultFont", 10, "bold")).pack(fill=tk.X)
        for lane_type in (sorted(used) if used else range(16)):
            row = tk.Frame(self._legend_body)
            row.pack(fill=tk.X, pady=1)
            tk.Frame(row, width=26, height=14, bg=road_lanes.lane_type_color(lane_type)).pack(side=tk.LEFT)
            label = f"type {lane_type}"
            if lane_type == road_lanes.TRAFFIC_LANE_TYPE:
                label += "  (traffic, confirmed)"
            if used:
                label += f"  -  {used[lane_type]} zones"
            tk.Label(row, text=label, anchor="w").pack(side=tk.LEFT, padx=8)
        tk.Label(self._legend_body, anchor="w", justify=tk.LEFT, wraplength=300, fg="#444",
                 text="\nOnly type 1 is confirmed; the other numbers are not named on purpose.\n\n"
                      "Arrows (every lane; white = traffic, dark = other types): lanes right of middleZone run "
                      "from the start node to the end node, lanes on the left run from the end to the start, a "
                      "OneWay segment runs all lanes start to end. This is the rule the corridor code uses; it "
                      "has not been checked in the game.\n\nYellow outline: selected lane. Cyan outline: lanes "
                      "that continue it through a shared node. Yellow line: selected segment. Dark blue line: "
                      "segment centre. Dashed orange / purple line: Decision / Intersection segment (lanes on Decision and NoTraffic segments are drawn only when Decision lanes / NoTraffic lanes is on, as build_corridors does not export them by default). Square "
                      "node: junction (3 or more segments), orange when one of its segments is Decision. "
                      "Yellow ring: end nodes of the selected lane.").pack(fill=tk.X)

    def _show_segment_info(self, segment_index):
        lines = road_lanes.describe_segment(self.world.road_network, segment_index)
        self.info_text.config(state="normal")
        self.info_text.delete("1.0", tk.END)
        self.info_text.insert(tk.END, "\n".join(lines))
        self.info_text.config(state="disabled")

    def open_profiles_dialog(self):
        rn = self.world.road_network if self.world else None
        if not rn or not rn.profiles:
            messagebox.showinfo("Profiles", "No road profiles in the loaded file.")
            return
        win = tk.Toplevel(self)
        win.title("Lane profiles")
        win.geometry("640x520")
        row = tk.Frame(win)
        row.pack(side=tk.TOP, fill=tk.X, padx=8, pady=6)
        tk.Label(row, text="Profile #").pack(side=tk.LEFT)
        entry = tk.Entry(row, width=8)
        entry.pack(side=tk.LEFT, padx=4)
        body = tk.Text(win, wrap="none", font=("Courier", 9))
        body.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=8, pady=(0, 8))

        def show(lines):
            body.config(state="normal")
            body.delete("1.0", tk.END)
            body.insert(tk.END, "\n".join(lines))
            body.config(state="disabled")

        def show_profile():
            try:
                index = int(entry.get())
            except ValueError:
                return
            if 0 <= index < len(rn.profiles):
                show(road_lanes.profile_lines(index, rn.profiles[index]))
            else:
                show([f"Profile {index} is out of range (0..{len(rn.profiles) - 1})."])

        entry.bind("<Return>", lambda e: show_profile())
        tk.Button(row, text="Show", command=show_profile).pack(side=tk.LEFT)
        tk.Button(row, text="Census", command=lambda: show(road_lanes.profile_census_lines(rn))).pack(side=tk.LEFT, padx=8)
        show(road_lanes.profile_census_lines(rn))

    def export_road_network_json(self):
        """Writes road_network.json: the road network as parsed (nodes, segments, roads, lane
        profiles), with no rotation or transform. Needs only the region file."""
        if self.world is None:
            messagebox.showerror("Export road_network.json", "No region file loaded.")
            return
        rn = self.world.road_network
        if not rn or not rn.nodes:
            messagebox.showwarning("Export road_network.json", "No road network in this file - nothing to export.")
            return
        data = build_road_network(rn)
        path = filedialog.asksaveasfilename(
            title="Export road_network.json", defaultextension=".json",
            initialfile="road_network.json", filetypes=[("JSON", "*.json")])
        if not path:
            return
        write_road_network_json(data, path)
        messagebox.showinfo("Export road_network.json", f"Wrote {path}\n" + "\n".join(road_network_summary(data)))

    def export_sections_json(self):
        """Writes sections.json for the runtime streamer: drivable-section
        boundary polygons plus each drivable section's related-section list.
        Only drivable boundaries are ever point-in-polygon tested at runtime
        (per the real NFSMW VisibleSectionManager::FindBoundary/
        FindClosestBoundary, confirmed against decomp source) - non-drivable
        sections are pulled in only via a drivable section's related list,
        never tested directly. A related ID is kept if it has a boundary OR
        stream data (a section with stream data but no boundary is real and
        must stay); only IDs with neither are dropped as non-existent.
        Also writes each section's depth (stacked) sections and the elevation
        triangles that choose between them, see export_sections.py."""
        if self.world is None:
            messagebox.showerror("Export sections.json", "No region file loaded.")
            return
        if self.stream_scenery is None:
            messagebox.showerror(
                "Export sections.json",
                "Load a stream file first (Open stream file...) - the export "
                "needs it to confirm which related section IDs actually have "
                "real data before they're written out.")
            return

        problem = stream_file_problem(self.stream_scenery)
        if problem:
            messagebox.showerror(
                "Export sections.json",
                problem + "\n\nThe file looks corrupt or is not the stream file of this region. Nothing was "
                "exported: with no scenery data every related section without a boundary would be dropped.")
            return

        sections, boundaryless_kept = build_sections(self.world, self.stream_scenery)

        if not sections:
            messagebox.showwarning("Export sections.json", "No drivable sections found - nothing to export.")
            return

        path = filedialog.asksaveasfilename(
            title="Export sections.json", defaultextension=".json",
            filetypes=[("JSON", "*.json")])
        if not path:
            return
        polys = build_elevation_polys(self.world)
        override_names = build_override_names(self.stream_scenery)
        write_sections_json(sections, path, polys, override_names)
        with_depth = sum(1 for s in sections if 'depth' in s)
        unreached = unreached_stream_sections(sections, self.stream_scenery)
        report = (
            f"Wrote {len(sections)} drivable sections to {path}\n"
            f"{with_depth} have depth sections, {len(polys)} elevation triangles, "
            f"{len(override_names)} override names written.\n"
            f"{len(boundaryless_kept)} related sections have stream data but no boundary (kept).\n"
            f"{len(unreached)} sections with scenery are in no related list.")
        if len(unreached) > 16:
            messagebox.showwarning(
                "Export sections.json",
                report + "\n\nThat is far too many: the runtime would stream all of them, or none. "
                "The stream file loaded here probably is not the one of this region file.")
        else:
            messagebox.showinfo("Export sections.json", report)

    def export_zones_json(self):
        """Writes zones.json for the runtime streamer: every TrackPathZone of
        every type, in the same raw region plane as sections.json. Barriers are
        not written. Needs only the region file."""
        if self.world is None:
            messagebox.showerror("Export zones.json", "No region file loaded.")
            return
        tp = self.world.track_paths
        if not tp or not tp.zones:
            messagebox.showwarning("Export zones.json", "No track path zones in this file - nothing to export.")
            return

        zones = build_zones(tp)

        path = filedialog.asksaveasfilename(
            title="Export zones.json", defaultextension=".json",
            initialfile="zones.json", filetypes=[("JSON", "*.json")])
        if not path:
            return
        write_zones_json(zones, path)
        per_type = "\n".join(f"  {name}: {n}" for name, n in count_by_type(zones))
        messagebox.showinfo("Export zones.json", f"Wrote {len(zones)} zones to {path}\n{per_type}")

    # Section info categories that start collapsed (long lists). Every other
    # category starts open. The choice is kept between clicks in self.info_open.
    INFO_COLLAPSED_BY_DEFAULT = ('scenery', 'overrides')

    def _insert_category(self, key, title, body_lines):
        """Adds a collapsible category to the info panel: a header line that
        toggles its body when clicked. Call with the Text in normal state."""
        is_open = self.info_open.setdefault(key, key not in self.INFO_COLLAPSED_BY_DEFAULT)
        header_tag, body_tag = f"hdr_{key}", f"body_{key}"
        arrow = "\u25bc" if is_open else "\u25b6"
        self.info_text.insert(tk.END, f"{arrow} {title}\n", (header_tag, "category"))
        self.info_text.insert(tk.END, "\n".join(f"    {line}" for line in body_lines) + "\n\n", (body_tag,))
        self.info_text.tag_configure(body_tag, elide=not is_open)
        self.info_text.tag_bind(header_tag, "<Button-1>", lambda e, k=key: self._toggle_category(k))
        self.info_text.tag_bind(header_tag, "<Enter>", lambda e: self.info_text.config(cursor="hand2"))
        self.info_text.tag_bind(header_tag, "<Leave>", lambda e: self.info_text.config(cursor=""))

    def _toggle_category(self, key):
        is_open = not self.info_open.get(key, True)
        self.info_open[key] = is_open
        header_tag = f"hdr_{key}"
        self.info_text.config(state="normal")
        self.info_text.tag_configure(f"body_{key}", elide=not is_open)
        ranges = self.info_text.tag_ranges(header_tag)
        if ranges:
            start = ranges[0]
            self.info_text.replace(start, f"{start}+1c", "\u25bc" if is_open else "\u25b6",
                                   (header_tag, "category"))
        self.info_text.config(state="disabled")
        return "break"

    def _show_info(self, b):
        self.info_text.config(state="normal")
        self.info_text.delete("1.0", tk.END)
        if b is None:
            self.info_text.insert(tk.END, "Click a section to inspect it.")
        else:
            rel = self.world.relations_by_id.get(b.ID)
            visible_ids = getattr(rel, 'visible_related_chunk_ids', rel.relatedChunkIDs if rel else [])
            stale_ids = getattr(rel, 'stale_related_chunk_ids', [])
            drivable = self.world.is_drivable(b.ID)
            drivable_str = {True: "yes", False: "no", None: "unknown"}[drivable]
            lines = [
                f"ID: {b.ID}  {self.format_section_label(b.ID)}",
                f"drivable: {drivable_str}",
                f"ID_over (toggle pair): {b.ID_over}",
                f"type: {b.type}",
                f"type1/type2: {b.type1}/{b.type2}",
                f"elevationHash: 0x{b.elevationHash:08X}",
                f"unk2: {b.unk2}   unk3: {b.unk3}",
                f"pos: ({b.pos[0]:.2f}, {b.pos[1]:.2f})",
                f"boundsMin: ({b.boundsMin[0]:.2f}, {b.boundsMin[1]:.2f})",
                f"boundsMax: ({b.boundsMax[0]:.2f}, {b.boundsMax[1]:.2f})",
            ]
            self.info_text.insert(tk.END, "\n".join(lines) + "\n\n")

            self._insert_category('points', f"Points ({b.numPoints})",
                                  [f"({p[0]:.2f}, {p[1]:.2f})" for p in b.points])

            def missing_reasons(i):
                reasons = []
                if i not in self.world.by_id:
                    reasons.append("no boundary")
                if self.stream_scenery is not None and not self.stream_scenery.has_data_for(i):
                    reasons.append("no stream data")
                return reasons

            present_visible = [i for i in visible_ids if not missing_reasons(i)]
            missing_visible = [i for i in visible_ids if missing_reasons(i)]
            present_stale = [i for i in stale_ids if not missing_reasons(i)]
            missing_stale = [i for i in stale_ids if missing_reasons(i)]

            self._insert_category('related', f"Related sections ({len(present_visible)})",
                                  [self.format_section_label(i) for i in present_visible] or ["(none)"])

            if stale_ids:
                self._insert_category(
                    'stale', f"Possibly stale ({len(present_stale)})",
                    ["unk1 < dataCount - untested hypothesis, see nfs_region_prostreet.py"]
                    + ([self.format_section_label(i) for i in present_stale] or ["(none)"]))

            not_in_file = [(i, False) for i in missing_visible] + [(i, True) for i in missing_stale]
            if not_in_file:
                body = []
                for i, is_stale in not_in_file:
                    reasons = ", ".join(missing_reasons(i))
                    stale_tag = ", stale" if is_stale else ""
                    body.append(f"{self.format_section_label(i)} - {reasons}{stale_tag}")
                self._insert_category('missing', f"Not in this file ({len(not_in_file)})", body)

            if self.stream_scenery is not None:
                stream_section = self.stream_scenery.sections.get(b.ID)
                if stream_section is not None:
                    body = []
                    for inst in stream_section.instances:
                        groups = self.stream_scenery.groups_for(b.ID, inst.instance_number)
                        group_str = (", groups: " + ", ".join(g.display_key() for g in groups)) if groups else ""
                        name = stream_section.name_for(inst)
                        name_str = f" ({name})" if name else ""
                        body.append(f"#{inst.instance_number} guid=0x{inst.scenery_guid:08X}{name_str}{group_str}")
                    self._insert_category('scenery', f"Scenery instances, stream file ({len(stream_section.instances)})",
                                          body or ["(none)"])
                else:
                    self._insert_category('scenery', "Scenery instances, stream file",
                                          ["no instance data for this section"])

                section_overrides = self.stream_scenery.overrides_for_section(b.ID)
                if section_overrides:
                    body = []
                    for _idx, ov, groups in section_overrides:
                        group_str = (", groups: " + ", ".join(g.display_key() for g in groups)) if groups else ""
                        body.append(f"instance #{ov.instance_number}: flags=0x{ov.instance_flags:04X}{group_str}")
                    self._insert_category('overrides', f"Override records ({len(section_overrides)})", body)
        self.info_text.config(state="disabled")


def _point_in_polygon(x, y, points):
    """Standard ray-casting point-in-polygon test."""
    inside = False
    n = len(points)
    for i in range(n):
        x1, y1 = points[i]
        x2, y2 = points[(i + 1) % n]
        if ((y1 > y) != (y2 > y)) and (x < (x2 - x1) * (y - y1) / (y2 - y1 + 1e-12) + x1):
            inside = not inside
    return inside


if __name__ == '__main__':
    path = sys.argv[1] if len(sys.argv) > 1 else None
    game = sys.argv[2] if len(sys.argv) > 2 else 'None'
    app = RegionViewerApp(path, game)
    app.mainloop()
