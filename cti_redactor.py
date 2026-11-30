"""
CTI Offline Media Redaction Tool (Glassmorphism Light Edition)
--------------------------------------------------------------
100% local, zero-network image & video redaction utility for Cyber Threat
Intelligence workflows. Strips all EXIF/metadata on export and enforces
non-destructive saves.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from tkinter import filedialog, messagebox

import customtkinter as ctk
import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageGrab, ImageTk

# Explicit NSFW classes targeted by default
EXPLICIT_CLASSES = {
    "FEMALE_GENITALIA_EXPOSED",
    "MALE_GENITALIA_EXPOSED",
    "FEMALE_BREAST_EXPOSED",
    "ANUS_EXPOSED",
    "BUTTOCKS_EXPOSED",
}

# Additional classes included when Aggressive Mode is enabled
COVERED_CLASSES = {
    "FEMALE_BREAST_COVERED",
    "FEMALE_GENITALIA_COVERED",
    "BUTTOCKS_COVERED",
}

IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".bmp", ".webp")
VIDEO_EXTENSIONS = (".mp4", ".mov", ".avi", ".mkv")
BOX_PADDING_RATIO = 0.15  # Expand detected boxes by 15% to prevent edge leaks

# Frosted Glassmorphism Light Palette (Minimal & High-Clarity)
COLORS = {
    "bg_window": "#EDF1F7",        # Cool frosted mist backdrop
    "bg_toolbar": "#F8FAFC",       # Translucent-feel top bar
    "bg_sidebar": "#F5F7FB",       # Frosted inspector rail
    "bg_card": "#FFFFFF",          # Crisp elevated glass card
    "bg_canvas": "#E4E9F2",        # Soft neutral canvas well
    "border": "#DCE3EE",           # Subtle glass hairline border
    "border_strong": "#CBD5E1",
    "accent": "#007AFF",           # Minimal primary accent
    "accent_hover": "#0063D1",
    "accent_soft": "#DBEAFE",      # High-contrast frosted blue pill
    "accent_soft_hover": "#BFDBFE",
    "danger": "#FF3B30",
    "danger_bg": "#FFF1F0",
    "success": "#15803D",
    "success_bg": "#DCFCE7",
    "text_primary": "#0F172A",     # Deep slate ink
    "text_secondary": "#64748B",   # Muted slate
    "btn_ghost": "#F1F5F9",        # Minimal frosted button
    "btn_ghost_hover": "#E2E8F0",
    "seg_bg": "#EEF2F6",
}

ctk.set_appearance_mode("light")
ctk.set_default_color_theme("blue")


class CTIRedactorApp:
    def __init__(self, root: ctk.CTk) -> None:
        self.root = root
        self.root.title("CTI Redactor — Offline")
        self.root.geometry("1280x850")
        self.root.minsize(1100, 760)  # Desktop-only minimum size
        self.root.configure(fg_color=COLORS["bg_window"])

        # Media & history state (unified for Images and Videos)
        self.media_type: str | None = None              # "image" or "video"
        self.original_path: str | None = None
        self.original_image: Image.Image | None = None  # Clean copy for Hold-to-Peek
        self.current_image: Image.Image | None = None   # Working image or current video frame
        self.history: list[Image.Image] = []            # In-memory undo stack (images)
        self.badge_counter: int = 1
        self._is_peeking: bool = False

        # Video playback & preview state
        self.video_original_path: str | None = None
        self.video_working_path: str | None = None
        self.video_temp_files: list[str] = []
        self.video_cap = None
        self.video_orig_cap = None
        self.video_fps: float = 30.0
        self.video_total_frames: int = 0
        self.video_frame_idx: int = 0
        self.video_is_playing: bool = False
        self._video_play_after_id: str | None = None

        # Display scaling, zoom & pan state
        self.display_photo: ImageTk.PhotoImage | None = None
        self.scale_factor: float = 1.0
        self.zoom_level: float = 1.0
        self.pan_x: float = 0.0
        self.pan_y: float = 0.0
        self.img_offset_x: int = 0
        self.img_offset_y: int = 0

        # Selection rectangle & panning state
        self.drag_start_x: int | None = None
        self.drag_start_y: int | None = None
        self.selection_rect_id: int | None = None
        self._pan_start_x: int | None = None
        self._pan_start_y: int | None = None

        # Animation & worker state
        self._resize_after_id: str | None = None
        self._zoom_anim_id: str | None = None
        self._pulse_after_id: str | None = None
        self._pulse_step: int = 0
        self._is_busy: bool = False

        # Lazy-loaded offline NudeDetector instance
        self.detector = None

        self._build_ui()
        self._bind_events()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        # Smooth window fade-in + launch info/warning modal
        self._fade_in_window(self.root, target_alpha=1.0)
        self.root.after(220, self._show_startup_warning)

    def _on_close(self) -> None:
        self._release_video()
        for tmp in self.video_temp_files:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        self.root.destroy()

    # ------------------------------------------------------------------
    # Smooth UI Animation Helpers
    # ------------------------------------------------------------------
    def _fade_in_window(
        self, win: tk.Misc, target_alpha: float = 1.0, step: float = 0.1, delay: int = 16
    ) -> None:
        try:
            win.attributes("-alpha", 0.0)
        except tk.TclError:
            return

        def _tick(alpha: float) -> None:
            if not win.winfo_exists():
                return
            next_alpha = min(target_alpha, alpha + step)
            try:
                win.attributes("-alpha", next_alpha)
            except tk.TclError:
                return
            if next_alpha < target_alpha:
                win.after(delay, _tick, next_alpha)

        win.after(delay, _tick, 0.0)

    def _start_scan_pulse(self, target_btn: ctk.CTkButton, base_text: str) -> None:
        self._stop_scan_pulse()
        self._pulse_step = 0

        def _tick() -> None:
            if not self._is_busy:
                return
            dots = "." * ((self._pulse_step % 3) + 1)
            target_btn.configure(text=f"{base_text}{dots}")
            self._pulse_step += 1
            self._pulse_after_id = self.root.after(320, _tick)

        _tick()

    def _stop_scan_pulse(self) -> None:
        if self._pulse_after_id is not None:
            self.root.after_cancel(self._pulse_after_id)
            self._pulse_after_id = None

    # ------------------------------------------------------------------
    # Startup Info & Warning Modal Popup (Frosted Glass)
    # ------------------------------------------------------------------
    def _show_startup_warning(self) -> None:
        font_family = "SF Pro Display"

        popup = ctk.CTkToplevel(self.root)
        popup.title("Notice & Authorized Use Warning")
        popup.geometry("550x445")
        popup.resizable(False, False)
        popup.configure(fg_color=COLORS["bg_window"])
        popup.transient(self.root)
        popup.grab_set()

        self.root.update_idletasks()
        px = self.root.winfo_x() + (self.root.winfo_width() - 550) // 2
        py = self.root.winfo_y() + (self.root.winfo_height() - 445) // 2
        popup.geometry(f"+{max(px, 40)}+{max(py, 40)}")
        popup.protocol("WM_DELETE_WINDOW", self._on_close)

        container = ctk.CTkFrame(
            popup,
            corner_radius=18,
            fg_color=COLORS["bg_card"],
            border_width=1,
            border_color=COLORS["border"],
        )
        container.pack(fill=tk.BOTH, expand=True, padx=18, pady=18)

        ctk.CTkLabel(
            container,
            text="CTI Offline Media Redactor",
            font=(font_family, 19, "bold"),
            text_color=COLORS["text_primary"],
        ).pack(anchor=tk.W, padx=22, pady=(20, 3))

        ctk.CTkLabel(
            container,
            text="100% Local & Air-Gap Ready Image & Video Redaction Utility",
            font=(font_family, 12),
            text_color=COLORS["text_secondary"],
        ).pack(anchor=tk.W, padx=22, pady=(0, 14))

        info_box = ctk.CTkFrame(
            container,
            corner_radius=12,
            fg_color=COLORS["bg_sidebar"],
            border_width=1,
            border_color=COLORS["border"],
        )
        info_box.pack(fill=tk.X, padx=22, pady=(0, 12))

        ctk.CTkLabel(
            info_box,
            text=(
                "Tool Information:\n"
                "• Runs 100% offline using local ONNX models (zero network/API calls).\n"
                "• Automatically strips all EXIF/metadata from exported images & videos.\n"
                "• Non-destructive: original evidence files are never overwritten."
            ),
            font=(font_family, 12),
            text_color=COLORS["text_primary"],
            justify=tk.LEFT,
        ).pack(anchor=tk.W, padx=14, pady=12)

        warn_box = ctk.CTkFrame(
            container,
            corner_radius=12,
            fg_color=COLORS["danger_bg"],
            border_width=1,
            border_color="#FCA5A5",
        )
        warn_box.pack(fill=tk.X, padx=22, pady=(0, 18))

        ctk.CTkLabel(
            warn_box,
            text=(
                "⚠  WARNING — AUTHORIZED USE ONLY\n"
                "This tool is intended strictly for legitimate Cyber Threat Intelligence "
                "(CTI), OSINT, and security reporting workflows. Unauthorized use, "
                "tampering with legal/forensic evidence, or processing unlawful material "
                "is strictly prohibited. Always manually verify auto-redacted media "
                "before distribution."
            ),
            font=(font_family, 12),
            text_color="#991B1B",
            justify=tk.LEFT,
            wraplength=445,
        ).pack(anchor=tk.W, padx=14, pady=12)

        btn_row = ctk.CTkFrame(container, fg_color="transparent")
        btn_row.pack(fill=tk.X, padx=22, pady=(0, 18))

        ctk.CTkButton(
            btn_row,
            text="Exit",
            width=96,
            height=36,
            corner_radius=10,
            font=(font_family, 13),
            fg_color=COLORS["btn_ghost"],
            hover_color=COLORS["btn_ghost_hover"],
            border_width=1,
            border_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            command=self._on_close,
        ).pack(side=tk.LEFT)

        ctk.CTkButton(
            btn_row,
            text="I Understand & Continue",
            width=195,
            height=36,
            corner_radius=10,
            font=(font_family, 13, "bold"),
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            text_color="#FFFFFF",
            command=popup.destroy,
        ).pack(side=tk.RIGHT)

        self._fade_in_window(popup, target_alpha=0.97)

    # ------------------------------------------------------------------
    # UI Construction (Frosted Glassmorphism + Minimal Navigation)
    # ------------------------------------------------------------------
    def _build_ui(self) -> None:
        font_family = "SF Pro Display"

        # === Top Frosted Toolbar ===
        toolbar = ctk.CTkFrame(
            self.root,
            height=60,
            corner_radius=0,
            fg_color=COLORS["bg_toolbar"],
        )
        toolbar.pack(side=tk.TOP, fill=tk.X)
        toolbar.pack_propagate(False)

        # Left: App Brand + Offline Status Pill
        title_frame = ctk.CTkFrame(toolbar, fg_color="transparent")
        title_frame.pack(side=tk.LEFT, padx=18)

        ctk.CTkLabel(
            title_frame,
            text="CTI Redactor",
            font=(font_family, 16, "bold"),
            text_color=COLORS["text_primary"],
        ).pack(side=tk.LEFT, padx=(0, 10))

        ctk.CTkLabel(
            title_frame,
            text="●  100% OFFLINE",
            font=(font_family, 10, "bold"),
            text_color=COLORS["success"],
            fg_color=COLORS["success_bg"],
            corner_radius=12,
            padx=10,
            pady=3,
        ).pack(side=tk.LEFT)

        # Center-Left: Frosted Zoom Pill Group
        zoom_pill = ctk.CTkFrame(
            toolbar,
            corner_radius=11,
            fg_color=COLORS["btn_ghost"],
            border_width=1,
            border_color=COLORS["border"],
        )
        zoom_pill.pack(side=tk.LEFT, padx=14)

        ctk.CTkButton(
            zoom_pill,
            text="−",
            width=30,
            height=28,
            corner_radius=8,
            font=(font_family, 14, "bold"),
            fg_color="transparent",
            hover_color=COLORS["btn_ghost_hover"],
            text_color=COLORS["text_primary"],
            command=lambda: self.adjust_zoom(0.8, animate=True),
        ).pack(side=tk.LEFT, padx=(2, 0), pady=2)

        self.zoom_btn = ctk.CTkButton(
            zoom_pill,
            text="100%",
            width=54,
            height=28,
            corner_radius=8,
            font=(font_family, 12, "bold"),
            fg_color=COLORS["bg_card"],
            hover_color=COLORS["btn_ghost_hover"],
            text_color=COLORS["text_primary"],
            command=self.reset_zoom,
        )
        self.zoom_btn.pack(side=tk.LEFT, padx=2, pady=2)

        ctk.CTkButton(
            zoom_pill,
            text="+",
            width=30,
            height=28,
            corner_radius=8,
            font=(font_family, 14, "bold"),
            fg_color="transparent",
            hover_color=COLORS["btn_ghost_hover"],
            text_color=COLORS["text_primary"],
            command=lambda: self.adjust_zoom(1.25, animate=True),
        ).pack(side=tk.LEFT, padx=(0, 2), pady=2)

        # Right: Grouped Minimal Navigation Controls
        actions_frame = ctk.CTkFrame(toolbar, fg_color="transparent")
        actions_frame.pack(side=tk.RIGHT, padx=18)

        self.peek_btn = ctk.CTkButton(
            actions_frame,
            text="👁 Peek",
            width=74,
            height=32,
            corner_radius=10,
            font=(font_family, 12),
            fg_color=COLORS["btn_ghost"],
            hover_color=COLORS["btn_ghost_hover"],
            border_width=1,
            border_color=COLORS["border"],
            text_color=COLORS["text_primary"],
        )
        self.peek_btn.pack(side=tk.LEFT, padx=(0, 6))
        self.peek_btn.bind("<ButtonPress-1>", self._start_peek)
        self.peek_btn.bind("<ButtonRelease-1>", self._stop_peek)

        ctk.CTkButton(
            actions_frame,
            text="Paste",
            width=62,
            height=32,
            corner_radius=10,
            font=(font_family, 12),
            fg_color=COLORS["btn_ghost"],
            hover_color=COLORS["btn_ghost_hover"],
            border_width=1,
            border_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            command=self.paste_from_clipboard,
        ).pack(side=tk.LEFT, padx=(0, 6))

        ctk.CTkButton(
            actions_frame,
            text="Copy",
            width=60,
            height=32,
            corner_radius=10,
            font=(font_family, 12),
            fg_color=COLORS["btn_ghost"],
            hover_color=COLORS["btn_ghost_hover"],
            border_width=1,
            border_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            command=self.copy_to_clipboard,
        ).pack(side=tk.LEFT)

        ctk.CTkFrame(
            actions_frame, width=1, height=22, fg_color=COLORS["border_strong"]
        ).pack(side=tk.LEFT, padx=10)

        self.undo_btn = ctk.CTkButton(
            actions_frame,
            text="↩ Undo",
            width=74,
            height=32,
            corner_radius=10,
            font=(font_family, 12),
            fg_color=COLORS["btn_ghost"],
            hover_color=COLORS["btn_ghost_hover"],
            border_width=1,
            border_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            state="disabled",
            command=self.undo,
        )
        self.undo_btn.pack(side=tk.LEFT, padx=(0, 6))

        ctk.CTkButton(
            actions_frame,
            text="Open Media",
            width=102,
            height=32,
            corner_radius=10,
            font=(font_family, 12, "bold"),
            fg_color=COLORS["bg_card"],
            hover_color=COLORS["btn_ghost_hover"],
            border_width=1,
            border_color=COLORS["border_strong"],
            text_color=COLORS["text_primary"],
            command=self.open_media,
        ).pack(side=tk.LEFT, padx=(0, 6))

        ctk.CTkButton(
            actions_frame,
            text="Save Redacted",
            width=120,
            height=32,
            corner_radius=10,
            font=(font_family, 12, "bold"),
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            text_color="#FFFFFF",
            command=self.save_media,
        ).pack(side=tk.LEFT)

        ctk.CTkFrame(
            self.root, height=1, corner_radius=0, fg_color=COLORS["border"]
        ).pack(side=tk.TOP, fill=tk.X)

        # === Fixed Desktop Workspace ===
        workspace = ctk.CTkFrame(self.root, fg_color="transparent", corner_radius=0)
        workspace.pack(side=tk.TOP, fill=tk.BOTH, expand=True, padx=16, pady=16)

        # --- Center Glass Canvas + Video Scrubber Column ---
        canvas_column = ctk.CTkFrame(workspace, fg_color="transparent", corner_radius=0)
        canvas_column.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 16))

        self.canvas_card = ctk.CTkFrame(
            canvas_column,
            corner_radius=18,
            fg_color=COLORS["bg_canvas"],
            border_width=1,
            border_color=COLORS["border"],
        )
        self.canvas_card.pack(side=tk.TOP, fill=tk.BOTH, expand=True)

        self.canvas = tk.Canvas(
            self.canvas_card,
            bg=COLORS["bg_canvas"],
            highlightthickness=0,
            cursor="crosshair",
        )
        self.canvas.pack(fill=tk.BOTH, expand=True, padx=10, pady=10)

        # Video Playback Bar (shown automatically when a video is loaded)
        self.video_bar = ctk.CTkFrame(
            canvas_column,
            height=48,
            corner_radius=14,
            fg_color=COLORS["bg_card"],
            border_width=1,
            border_color=COLORS["border"],
        )

        self.play_btn = ctk.CTkButton(
            self.video_bar,
            text="▶  Play",
            width=82,
            height=30,
            corner_radius=9,
            font=(font_family, 12, "bold"),
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            text_color="#FFFFFF",
            command=self.toggle_video_playback,
        )
        self.play_btn.pack(side=tk.LEFT, padx=(10, 10), pady=8)

        self.video_slider = ctk.CTkSlider(
            self.video_bar,
            from_=0,
            to=1,
            button_color=COLORS["accent"],
            button_hover_color=COLORS["accent_hover"],
            progress_color=COLORS["accent"],
            fg_color=COLORS["seg_bg"],
            command=self._on_video_scrub,
        )
        self.video_slider.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10))

        self.video_frame_label = ctk.CTkLabel(
            self.video_bar,
            text="0 / 0",
            font=(font_family, 11, "bold"),
            text_color=COLORS["text_secondary"],
            width=76,
        )
        self.video_frame_label.pack(side=tk.RIGHT, padx=(0, 12))

        # --- Fixed Desktop Frosted Sidebar (340px wide) ---
        sidebar = ctk.CTkFrame(
            workspace,
            width=340,
            corner_radius=18,
            fg_color=COLORS["bg_sidebar"],
            border_width=1,
            border_color=COLORS["border"],
        )
        sidebar.pack(side=tk.RIGHT, fill=tk.Y)
        sidebar.pack_propagate(False)

        # Section 1: Canvas Tool & Redaction Style (Clearly Separated)
        ctk.CTkLabel(
            sidebar,
            text="TOOLS & REDACTION STYLE",
            font=(font_family, 10, "bold"),
            text_color=COLORS["text_secondary"],
        ).pack(anchor=tk.W, padx=18, pady=(14, 5))

        style_card = ctk.CTkFrame(
            sidebar,
            corner_radius=14,
            fg_color=COLORS["bg_card"],
            border_width=1,
            border_color=COLORS["border"],
        )
        style_card.pack(fill=tk.X, padx=14, pady=(0, 12))

        # Sub-section A: Canvas Tool (Manual Action)
        ctk.CTkLabel(
            style_card,
            text="1. Canvas Tool (Mouse Action)",
            font=(font_family, 11, "bold"),
            text_color=COLORS["text_secondary"],
        ).pack(anchor=tk.W, padx=12, pady=(10, 4))

        self.tool_var = ctk.StringVar(value="Redact")
        ctk.CTkSegmentedButton(
            style_card,
            values=["Redact", "Red Box", "Step Badge"],
            variable=self.tool_var,
            font=(font_family, 11, "bold"),
            corner_radius=10,
            fg_color=COLORS["seg_bg"],
            selected_color=COLORS["accent_soft"],
            selected_hover_color=COLORS["accent_soft_hover"],
            unselected_color=COLORS["seg_bg"],
            unselected_hover_color=COLORS["btn_ghost_hover"],
            text_color=COLORS["text_primary"],
            height=30,
        ).pack(fill=tk.X, padx=12, pady=(0, 10))

        # Clean separator between Canvas Tool and Redaction Style
        ctk.CTkFrame(
            style_card, height=1, fg_color=COLORS["border"]
        ).pack(fill=tk.X, padx=12, pady=(0, 10))

        # Sub-section B: Redaction Effect Style
        ctk.CTkLabel(
            style_card,
            text="2. Redaction Effect",
            font=(font_family, 11, "bold"),
            text_color=COLORS["text_secondary"],
        ).pack(anchor=tk.W, padx=12, pady=(0, 4))

        self.mode_var = ctk.StringVar(value="Solid Black")
        ctk.CTkSegmentedButton(
            style_card,
            values=["Solid Black", "Gaussian Blur", "Pixelate"],
            variable=self.mode_var,
            font=(font_family, 11, "bold"),
            corner_radius=10,
            fg_color=COLORS["seg_bg"],
            selected_color=COLORS["accent_soft"],
            selected_hover_color=COLORS["accent_soft_hover"],
            unselected_color=COLORS["seg_bg"],
            unselected_hover_color=COLORS["btn_ghost_hover"],
            text_color=COLORS["text_primary"],
            height=30,
        ).pack(fill=tk.X, padx=12, pady=(0, 10))

        strength_hdr = ctk.CTkFrame(style_card, fg_color="transparent")
        strength_hdr.pack(fill=tk.X, padx=12)

        ctk.CTkLabel(
            strength_hdr,
            text="Strength / Block Size",
            font=(font_family, 12),
            text_color=COLORS["text_primary"],
        ).pack(side=tk.LEFT)

        self.strength_var = ctk.IntVar(value=20)
        self.strength_label = ctk.CTkLabel(
            strength_hdr,
            text="20",
            font=(font_family, 12, "bold"),
            text_color=COLORS["accent"],
            fg_color=COLORS["accent_soft"],
            corner_radius=8,
            width=38,
        )
        self.strength_label.pack(side=tk.RIGHT)

        ctk.CTkSlider(
            style_card,
            from_=5,
            to=50,
            number_of_steps=45,
            variable=self.strength_var,
            button_color=COLORS["accent"],
            button_hover_color=COLORS["accent_hover"],
            progress_color=COLORS["accent"],
            fg_color=COLORS["seg_bg"],
            command=self._on_strength_change,
        ).pack(fill=tk.X, padx=12, pady=(6, 12))

        # Section 2: Local AI Auto-Detect Card (Works on both Images & Videos)
        ctk.CTkLabel(
            sidebar,
            text="LOCAL AI AUTO-DETECT (IMAGE & VIDEO)",
            font=(font_family, 10, "bold"),
            text_color=COLORS["text_secondary"],
        ).pack(anchor=tk.W, padx=18, pady=(2, 5))

        ai_card = ctk.CTkFrame(
            sidebar,
            corner_radius=14,
            fg_color=COLORS["bg_card"],
            border_width=1,
            border_color=COLORS["border"],
        )
        ai_card.pack(fill=tk.X, padx=14, pady=(0, 12))

        conf_hdr = ctk.CTkFrame(ai_card, fg_color="transparent")
        conf_hdr.pack(fill=tk.X, padx=12, pady=(10, 0))

        ctk.CTkLabel(
            conf_hdr,
            text="Confidence Threshold",
            font=(font_family, 12),
            text_color=COLORS["text_primary"],
        ).pack(side=tk.LEFT)

        self.confidence_var = ctk.DoubleVar(value=0.25)
        self.confidence_label = ctk.CTkLabel(
            conf_hdr,
            text="0.25",
            font=(font_family, 12, "bold"),
            text_color=COLORS["accent"],
            fg_color=COLORS["accent_soft"],
            corner_radius=8,
            width=44,
        )
        self.confidence_label.pack(side=tk.RIGHT)

        ctk.CTkSlider(
            ai_card,
            from_=0.10,
            to=0.80,
            number_of_steps=70,
            variable=self.confidence_var,
            button_color=COLORS["accent"],
            button_hover_color=COLORS["accent_hover"],
            progress_color=COLORS["accent"],
            fg_color=COLORS["seg_bg"],
            command=self._on_confidence_change,
        ).pack(fill=tk.X, padx=12, pady=(6, 10))

        self.aggressive_var = ctk.BooleanVar(value=False)
        ctk.CTkSwitch(
            ai_card,
            text="Aggressive (*_COVERED)",
            variable=self.aggressive_var,
            font=(font_family, 12),
            text_color=COLORS["text_primary"],
            progress_color=COLORS["accent"],
            button_color="#FFFFFF",
            fg_color=COLORS["border_strong"],
        ).pack(anchor=tk.W, padx=12, pady=(0, 12))

        self.auto_nsfw_btn = ctk.CTkButton(
            ai_card,
            text="✦  Auto-Redact NSFW",
            height=36,
            corner_radius=11,
            font=(font_family, 13, "bold"),
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            text_color="#FFFFFF",
            command=self.auto_redact_nsfw,
        )
        self.auto_nsfw_btn.pack(fill=tk.X, padx=12, pady=(0, 8))

        self.auto_faces_btn = ctk.CTkButton(
            ai_card,
            text="☺  Auto-Redact Faces",
            height=34,
            corner_radius=11,
            font=(font_family, 12, "bold"),
            fg_color=COLORS["btn_ghost"],
            hover_color=COLORS["btn_ghost_hover"],
            border_width=1,
            border_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            command=self.auto_redact_faces,
        )
        self.auto_faces_btn.pack(fill=tk.X, padx=12, pady=(0, 12))

        # Section 3: Workflow Tools Card
        ctk.CTkLabel(
            sidebar,
            text="WORKFLOW TOOLS",
            font=(font_family, 10, "bold"),
            text_color=COLORS["text_secondary"],
        ).pack(anchor=tk.W, padx=18, pady=(2, 5))

        workflow_card = ctk.CTkFrame(
            sidebar,
            corner_radius=14,
            fg_color=COLORS["bg_card"],
            border_width=1,
            border_color=COLORS["border"],
        )
        workflow_card.pack(fill=tk.X, padx=14, pady=(0, 8))

        self.batch_btn = ctk.CTkButton(
            workflow_card,
            text="▤  Batch Folder Mode...",
            height=34,
            corner_radius=11,
            font=(font_family, 12, "bold"),
            fg_color=COLORS["btn_ghost"],
            hover_color=COLORS["btn_ghost_hover"],
            border_width=1,
            border_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            command=self.open_batch_dialog,
        )
        self.batch_btn.pack(fill=tk.X, padx=12, pady=10)

        # Quick Navigation & OpSec Footer
        ctk.CTkLabel(
            sidebar,
            text=(
                "Navigation & OpSec\n"
                "• Open or Paste (Cmd+V) any Image or Video\n"
                "• Hold Space: Peek Original  |  Right-drag: Pan\n"
                "• 100% Offline • EXIF Stripped on Export"
            ),
            font=(font_family, 11),
            text_color=COLORS["text_secondary"],
            justify=tk.LEFT,
        ).pack(side=tk.BOTTOM, anchor=tk.W, padx=18, pady=10)

        # === Bottom Frosted Status Bar ===
        ctk.CTkFrame(
            self.root, height=1, corner_radius=0, fg_color=COLORS["border"]
        ).pack(side=tk.BOTTOM, fill=tk.X)

        status_bar = ctk.CTkFrame(
            self.root,
            height=30,
            corner_radius=0,
            fg_color=COLORS["bg_toolbar"],
        )
        status_bar.pack(side=tk.BOTTOM, fill=tk.X)
        status_bar.pack_propagate(False)

        self.status_var = tk.StringVar(
            value="Ready (Offline Mode). Open or paste (Cmd+V) an image or video."
        )
        ctk.CTkLabel(
            status_bar,
            textvariable=self.status_var,
            font=(font_family, 11),
            text_color=COLORS["text_secondary"],
            anchor=tk.W,
        ).pack(side=tk.LEFT, padx=18)

    # ------------------------------------------------------------------
    # Event Bindings
    # ------------------------------------------------------------------
    def _bind_events(self) -> None:
        for seq in ("<Control-z>", "<Control-Z>", "<Command-z>", "<Command-Z>"):
            self.root.bind(seq, lambda _e: self.undo())
        for seq in ("<Control-v>", "<Control-V>", "<Command-v>", "<Command-V>"):
            self.root.bind(seq, lambda _e: self.paste_from_clipboard())
        for seq in ("<Control-c>", "<Control-C>", "<Command-c>", "<Command-C>"):
            self.root.bind(seq, lambda _e: self.copy_to_clipboard())
        for seq in ("<Command-equal>", "<Command-plus>", "<Control-equal>", "<Control-plus>"):
            self.root.bind(seq, lambda _e: self.adjust_zoom(1.25, animate=True))
        for seq in ("<Command-minus>", "<Control-minus>"):
            self.root.bind(seq, lambda _e: self.adjust_zoom(0.8, animate=True))
        for seq in ("<Command-0>", "<Control-0>"):
            self.root.bind(seq, lambda _e: self.reset_zoom())

        self.root.bind("<KeyPress-space>", self._start_peek)
        self.root.bind("<KeyRelease-space>", self._stop_peek)

        self.canvas.bind("<Configure>", self._on_canvas_resize)
        self.canvas.bind("<ButtonPress-1>", self._on_mouse_down)
        self.canvas.bind("<B1-Motion>", self._on_mouse_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_mouse_up)

        for btn in ("2", "3"):
            self.canvas.bind(f"<ButtonPress-{btn}>", self._on_pan_start)
            self.canvas.bind(f"<B{btn}-Motion>", self._on_pan_drag)
            self.canvas.bind(f"<ButtonRelease-{btn}>", self._on_pan_end)

        self.canvas.bind("<MouseWheel>", self._on_mouse_wheel)
        self.canvas.bind("<Button-4>", lambda _e: self.adjust_zoom(1.15))
        self.canvas.bind("<Button-5>", lambda _e: self.adjust_zoom(0.87))

    def _on_strength_change(self, value: float) -> None:
        self.strength_label.configure(text=str(int(round(value))))

    def _on_confidence_change(self, value: float) -> None:
        self.confidence_label.configure(text=f"{float(value):.2f}")

    # ------------------------------------------------------------------
    # Before / After Hold-to-Peek Original (Images & Videos)
    # ------------------------------------------------------------------
    def _start_peek(self, event: tk.Event | None = None) -> None:
        if self._is_peeking or self.current_image is None:
            return
        focused = self.root.focus_get()
        if event and getattr(event, "keysym", "") == "space" and isinstance(focused, tk.Entry):
            return

        if self.media_type == "video" and self.video_orig_cap is not None:
            import cv2

            self._pause_video()
            self.video_orig_cap.set(cv2.CAP_PROP_POS_FRAMES, self.video_frame_idx)
            ret, bgr = self.video_orig_cap.read()
            if ret:
                self._is_peeking = True
                self._render_image(override_image=Image.fromarray(bgr[:, :, ::-1]))
                self.status_var.set("Peeking at ORIGINAL unredacted video frame...")
        elif self.original_image is not None:
            self._is_peeking = True
            self._render_image(override_image=self.original_image)
            self.status_var.set("Peeking at ORIGINAL unredacted image (release to return)...")

    def _stop_peek(self, _event: tk.Event | None = None) -> None:
        if not self._is_peeking:
            return
        self._is_peeking = False
        self._render_image()
        self.status_var.set("Returned to redacted working view.")

    # ------------------------------------------------------------------
    # Smooth Zoom & Pan Controls
    # ------------------------------------------------------------------
    def adjust_zoom(self, factor: float, animate: bool = False) -> None:
        if self.current_image is None:
            return
        target_zoom = max(0.25, min(6.0, self.zoom_level * factor))
        if abs(target_zoom - self.zoom_level) < 0.001:
            return
        if animate:
            self._animate_zoom_to(target_zoom)
        else:
            self.zoom_level = target_zoom
            self.zoom_btn.configure(text=f"{int(round(self.zoom_level * 100))}%")
            self._render_image()

    def _animate_zoom_to(self, target_zoom: float, steps: int = 5) -> None:
        if self._zoom_anim_id is not None:
            self.root.after_cancel(self._zoom_anim_id)
            self._zoom_anim_id = None

        start_zoom = self.zoom_level

        def _step(idx: int) -> None:
            t = idx / steps
            eased = 1 - (1 - t) ** 3
            self.zoom_level = start_zoom + (target_zoom - start_zoom) * eased
            self.zoom_btn.configure(text=f"{int(round(self.zoom_level * 100))}%")
            self._render_image()
            if idx < steps:
                self._zoom_anim_id = self.root.after(14, _step, idx + 1)
            else:
                self._zoom_anim_id = None

        _step(1)

    def reset_zoom(self) -> None:
        if self.current_image is None:
            return
        self.pan_x = 0.0
        self.pan_y = 0.0
        self._animate_zoom_to(1.0)

    def _on_mouse_wheel(self, event: tk.Event) -> None:
        if self.current_image is None:
            return
        factor = 1.12 if event.delta > 0 else 0.89
        self.adjust_zoom(factor, animate=False)

    def _on_pan_start(self, event: tk.Event) -> None:
        if self.current_image is None:
            return
        self._pan_start_x = event.x
        self._pan_start_y = event.y
        self.canvas.configure(cursor="fleur")

    def _on_pan_drag(self, event: tk.Event) -> None:
        if self._pan_start_x is None or self._pan_start_y is None:
            return
        dx = event.x - self._pan_start_x
        dy = event.y - self._pan_start_y
        self._pan_start_x = event.x
        self._pan_start_y = event.y
        self.pan_x += dx
        self.pan_y += dy
        self._render_image()

    def _on_pan_end(self, _event: tk.Event) -> None:
        self._pan_start_x = None
        self._pan_start_y = None
        self.canvas.configure(cursor="crosshair")

    # ------------------------------------------------------------------
    # Video Playback & Scrubber Controls (Unified Canvas Player)
    # ------------------------------------------------------------------
    def _release_video(self) -> None:
        self._pause_video()
        if self.video_cap is not None:
            self.video_cap.release()
            self.video_cap = None
        if self.video_orig_cap is not None:
            self.video_orig_cap.release()
            self.video_orig_cap = None
        self.video_bar.pack_forget()

    def _load_video_from_path(self, path: str, working_path: str | None = None) -> None:
        import cv2

        self._release_video()
        abs_path = os.path.abspath(path)
        play_path = os.path.abspath(working_path) if working_path else abs_path

        cap = cv2.VideoCapture(play_path)
        if not cap.isOpened():
            raise RuntimeError("Could not open video file.")

        self.media_type = "video"
        self.original_path = abs_path
        self.video_original_path = abs_path
        self.video_working_path = play_path
        self.video_cap = cap
        self.video_orig_cap = cv2.VideoCapture(abs_path)
        self.video_fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        self.video_total_frames = max(1, int(cap.get(cv2.CAP_PROP_FRAME_COUNT)))
        self.video_frame_idx = 0
        self.history.clear()
        self._update_undo_button()

        self.video_slider.configure(from_=0, to=max(1, self.video_total_frames - 1))
        self.video_slider.set(0)
        self.video_bar.pack(side=tk.BOTTOM, fill=tk.X, pady=(10, 0))

        self.zoom_level = 1.0
        self.pan_x = 0.0
        self.pan_y = 0.0
        self.zoom_btn.configure(text="100%")

        self._seek_video_frame(0)
        tag = "Redacted Video Preview" if working_path else "Loaded Video"
        self.status_var.set(
            f"{tag}: {os.path.basename(abs_path)} ({self.video_total_frames} frames @ {self.video_fps:.1f} fps)"
        )

    def _seek_video_frame(self, idx: int) -> None:
        if self.video_cap is None:
            return
        import cv2

        idx = max(0, min(idx, self.video_total_frames - 1))
        self.video_frame_idx = idx
        self.video_cap.set(cv2.CAP_PROP_POS_FRAMES, idx)
        ret, bgr = self.video_cap.read()
        if ret:
            self.current_image = Image.fromarray(bgr[:, :, ::-1])
            self._render_image()
            self.video_frame_label.configure(
                text=f"{idx + 1} / {self.video_total_frames}"
            )
            self.video_slider.set(idx)

    def _on_video_scrub(self, value: float) -> None:
        if self.media_type != "video" or self.video_cap is None:
            return
        self._pause_video()
        self._seek_video_frame(int(round(value)))

    def toggle_video_playback(self) -> None:
        if self.media_type != "video" or self.video_cap is None:
            return
        if self.video_is_playing:
            self._pause_video()
        else:
            if self.video_frame_idx >= self.video_total_frames - 1:
                self._seek_video_frame(0)
            self.video_is_playing = True
            self.play_btn.configure(text="⏸  Pause")
            self._play_next_frame()

    def _pause_video(self) -> None:
        self.video_is_playing = False
        if self._video_play_after_id is not None:
            self.root.after_cancel(self._video_play_after_id)
            self._video_play_after_id = None
        if hasattr(self, "play_btn"):
            self.play_btn.configure(text="▶  Play")

    def _play_next_frame(self) -> None:
        if not self.video_is_playing or self.video_cap is None:
            return
        ret, bgr = self.video_cap.read()
        if not ret:
            self._pause_video()
            return
        self.video_frame_idx = min(self.video_frame_idx + 1, self.video_total_frames - 1)
        self.current_image = Image.fromarray(bgr[:, :, ::-1])
        self._render_image()
        self.video_slider.set(self.video_frame_idx)
        self.video_frame_label.configure(
            text=f"{self.video_frame_idx + 1} / {self.video_total_frames}"
        )
        delay_ms = max(15, int(1000 / self.video_fps))
        self._video_play_after_id = self.root.after(delay_ms, self._play_next_frame)

    # ------------------------------------------------------------------
    # Clipboard Paste & Copy (Supports Images & Copied Video Files)
    # ------------------------------------------------------------------
    def paste_from_clipboard(self) -> None:
        if self._is_busy:
            return
        try:
            clip = ImageGrab.grabclipboard()
            if isinstance(clip, Image.Image):
                self._release_video()
                rgb = clip.convert("RGB")
                self.media_type = "image"
                self.original_image = rgb.copy()
                self.current_image = rgb
                self.original_path = None
                self.history.clear()
                self.badge_counter = 1
                self._update_undo_button()
                self.zoom_level = 1.0
                self.pan_x = 0.0
                self.pan_y = 0.0
                self.zoom_btn.configure(text="100%")
                self._render_image()
                w, h = self.current_image.size
                self.status_var.set(f"Pasted image from clipboard ({w}×{h}).")
            elif isinstance(clip, list) and clip:
                first_path = clip[0]
                if os.path.isfile(first_path):
                    self._load_media_from_path(first_path)
            else:
                self.status_var.set("Clipboard does not contain an image or video file.")
        except Exception as exc:
            messagebox.showerror("Paste Error", f"Failed to read clipboard:\n{exc}")

    def copy_to_clipboard(self) -> None:
        if self.current_image is None:
            messagebox.showinfo("No Media", "Open or paste an image or video first.")
            return

        tmp_path = None
        try:
            clean_img = Image.fromarray(np.array(self.current_image))
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                tmp_path = tmp.name
            clean_img.save(tmp_path, format="PNG")

            if sys.platform == "darwin":
                script = (
                    f'set the clipboard to (read (POSIX file "{tmp_path}") as «class PNGf»)'
                )
                subprocess.run(["osascript", "-e", script], check=True)
            elif sys.platform == "win32":
                ps_cmd = (
                    "Add-Type -AssemblyName System.Windows.Forms; "
                    f"[System.Windows.Forms.Clipboard]::SetImage("
                    f"[System.Drawing.Image]::FromFile('{tmp_path}'))"
                )
                subprocess.run(["powershell", "-NoProfile", "-Command", ps_cmd], check=True)
            else:
                subprocess.run(
                    ["xclip", "-selection", "clipboard", "-t", "image/png", "-i", tmp_path],
                    check=True,
                )

            label = "current video frame" if self.media_type == "video" else "redacted image"
            self.status_var.set(f"Copied {label} to clipboard (EXIF stripped).")
        except Exception as exc:
            messagebox.showerror("Copy Error", f"Failed to copy to clipboard:\n{exc}")
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    # ------------------------------------------------------------------
    # Unified File Operations (Images & Videos, Non-Destructive)
    # ------------------------------------------------------------------
    def _load_media_from_path(self, path: str) -> None:
        ext = os.path.splitext(path)[1].lower()
        if ext in VIDEO_EXTENSIONS:
            self._load_video_from_path(path)
            return

        self._release_video()
        with Image.open(path) as img:
            rgb = img.convert("RGB")
        self.media_type = "image"
        self.original_image = rgb.copy()
        self.current_image = rgb
        self.original_path = os.path.abspath(path)
        self.history.clear()
        self.badge_counter = 1
        self._update_undo_button()
        self.zoom_level = 1.0
        self.pan_x = 0.0
        self.pan_y = 0.0
        self.zoom_btn.configure(text="100%")
        self._render_image()
        w, h = self.current_image.size
        self.status_var.set(f"Loaded Image: {os.path.basename(path)} ({w}×{h})")

    def open_media(self) -> None:
        if self._is_busy:
            return
        path = filedialog.askopenfilename(
            title="Open Evidence Image or Video",
            filetypes=[
                (
                    "All Supported Media",
                    "*.png *.jpg *.jpeg *.bmp *.webp *.mp4 *.mov *.avi *.mkv",
                ),
                ("Image Files", "*.png *.jpg *.jpeg *.bmp *.webp"),
                ("Video Files", "*.mp4 *.mov *.avi *.mkv"),
                ("All Files", "*.*"),
            ],
        )
        if not path:
            return

        try:
            self._load_media_from_path(path)
        except Exception as exc:
            messagebox.showerror("Open Error", f"Failed to open media:\n{exc}")

    def save_media(self) -> None:
        if self.current_image is None:
            messagebox.showinfo("No Media", "Open or paste an image or video before saving.")
            return

        base_name = (
            os.path.splitext(os.path.basename(self.original_path))[0]
            if self.original_path
            else "evidence"
        )

        # Save Video
        if self.media_type == "video" and self.video_working_path:
            save_path = filedialog.asksaveasfilename(
                title="Save Redacted Video Copy (.mp4)",
                initialfile=f"{base_name}_redacted.mp4",
                defaultextension=".mp4",
                filetypes=[("MP4 Video", "*.mp4")],
            )
            if not save_path:
                return
            if self.original_path and os.path.abspath(save_path) == self.original_path:
                messagebox.showwarning(
                    "OpSec Warning",
                    "Cannot overwrite the original evidence video. Choose a new filename.",
                )
                return
            try:
                shutil.copy2(self.video_working_path, save_path)
                self.status_var.set(
                    f"Saved redacted video copy: {os.path.basename(save_path)}"
                )
            except Exception as exc:
                messagebox.showerror("Save Error", f"Failed to save video:\n{exc}")
            return

        # Save Image (EXIF stripped)
        save_path = filedialog.asksaveasfilename(
            title="Save Redacted Copy (EXIF Stripped)",
            initialfile=f"{base_name}_redacted.png",
            defaultextension=".png",
            filetypes=[
                ("PNG Image", "*.png"),
                ("JPEG Image", "*.jpg;*.jpeg"),
            ],
        )
        if not save_path:
            return

        if self.original_path and os.path.abspath(save_path) == self.original_path:
            messagebox.showwarning(
                "OpSec Warning",
                "Cannot overwrite the original evidence file. Choose a new filename.",
            )
            return

        try:
            clean_img = Image.fromarray(np.array(self.current_image))
            ext = os.path.splitext(save_path)[1].lower()
            if ext in (".jpg", ".jpeg"):
                clean_img.save(save_path, format="JPEG", quality=95)
            else:
                clean_img.save(save_path, format="PNG")

            self.status_var.set(
                f"Saved redacted copy (metadata stripped): {os.path.basename(save_path)}"
            )
        except Exception as exc:
            messagebox.showerror("Save Error", f"Failed to save image:\n{exc}")

    # ------------------------------------------------------------------
    # History / Undo
    # ------------------------------------------------------------------
    def _push_history(self) -> None:
        if self.media_type == "image" and self.current_image is not None:
            self.history.append(self.current_image.copy())
            self._update_undo_button()

    def undo(self) -> None:
        if not self.history or self._is_busy or self.media_type != "image":
            return
        self.current_image = self.history.pop()
        self._update_undo_button()
        self._render_image()
        self.status_var.set(f"Undid last action. ({len(self.history)} steps left)")

    def _update_undo_button(self) -> None:
        self.undo_btn.configure(state="normal" if self.history else "disabled")

    # ------------------------------------------------------------------
    # Canvas Rendering, Debounced Resize & Coordinate Mapping
    # ------------------------------------------------------------------
    def _on_canvas_resize(self, _event: tk.Event) -> None:
        if self._resize_after_id is not None:
            self.root.after_cancel(self._resize_after_id)
        self._resize_after_id = self.root.after(40, self._redraw_canvas)

    def _redraw_canvas(self) -> None:
        self._resize_after_id = None
        if self.current_image is not None:
            self._render_image()
        else:
            self._draw_empty_state()

    def _draw_empty_state(self) -> None:
        self.canvas.delete("all")
        w = max(self.canvas.winfo_width(), 400)
        h = max(self.canvas.winfo_height(), 300)
        self.canvas.create_text(
            w // 2,
            h // 2 - 14,
            text="No Evidence Media Loaded",
            fill=COLORS["text_primary"],
            font=("SF Pro Display", 17, "bold"),
        )
        self.canvas.create_text(
            w // 2,
            h // 2 + 14,
            text="Click 'Open Media' or press Cmd+V to paste an image or video",
            fill=COLORS["text_secondary"],
            font=("SF Pro Display", 12),
        )

    def _render_image(self, override_image: Image.Image | None = None) -> None:
        img_to_draw = override_image if override_image is not None else self.current_image
        if img_to_draw is None:
            return

        canvas_w = max(self.canvas.winfo_width(), 1)
        canvas_h = max(self.canvas.winfo_height(), 1)
        img_w, img_h = img_to_draw.size

        base_scale = min(canvas_w / img_w, canvas_h / img_h, 1.0)
        self.scale_factor = base_scale * self.zoom_level

        disp_w = max(int(img_w * self.scale_factor), 1)
        disp_h = max(int(img_h * self.scale_factor), 1)

        resized = img_to_draw.resize((disp_w, disp_h), Image.Resampling.LANCZOS)
        self.display_photo = ImageTk.PhotoImage(resized)

        self.img_offset_x = int((canvas_w - disp_w) / 2 + self.pan_x)
        self.img_offset_y = int((canvas_h - disp_h) / 2 + self.pan_y)

        self.canvas.delete("all")
        self.canvas.create_image(
            self.img_offset_x, self.img_offset_y, anchor=tk.NW, image=self.display_photo
        )

    def _canvas_to_image_point(self, cx: int, cy: int) -> tuple[int, int] | None:
        if self.current_image is None:
            return None
        img_w, img_h = self.current_image.size
        x = int((cx - self.img_offset_x) / self.scale_factor)
        y = int((cy - self.img_offset_y) / self.scale_factor)
        if 0 <= x <= img_w and 0 <= y <= img_h:
            return (x, y)
        return None

    def _canvas_to_image_coords(
        self, cx1: int, cy1: int, cx2: int, cy2: int
    ) -> tuple[int, int, int, int] | None:
        if self.current_image is None:
            return None

        img_w, img_h = self.current_image.size
        x1 = int((min(cx1, cx2) - self.img_offset_x) / self.scale_factor)
        y1 = int((min(cy1, cy2) - self.img_offset_y) / self.scale_factor)
        x2 = int((max(cx1, cx2) - self.img_offset_x) / self.scale_factor)
        y2 = int((max(cy1, cy2) - self.img_offset_y) / self.scale_factor)

        x1 = max(0, min(x1, img_w))
        y1 = max(0, min(y1, img_h))
        x2 = max(0, min(x2, img_w))
        y2 = max(0, min(y2, img_h))

        if (x2 - x1) < 5 or (y2 - y1) < 5:
            return None
        return (x1, y1, x2, y2)

    # ------------------------------------------------------------------
    # Mouse Selection & Analyst Annotation Handling
    # ------------------------------------------------------------------
    def _on_mouse_down(self, event: tk.Event) -> None:
        if self.current_image is None or self._is_busy or self._is_peeking:
            return
        if self.media_type == "video":
            self.status_var.set("Use Auto-Redact NSFW / Faces on videos, or Copy frame to edit.")
            return

        if self.tool_var.get() == "Step Badge":
            pt = self._canvas_to_image_point(event.x, event.y)
            if pt is not None:
                self._push_history()
                self._draw_step_badge(self.current_image, pt[0], pt[1], self.badge_counter)
                self.status_var.set(f"Placed Step Badge #{self.badge_counter} at {pt}.")
                self.badge_counter += 1
                self._render_image()
            return

        self.drag_start_x = event.x
        self.drag_start_y = event.y
        self.selection_rect_id = self.canvas.create_rectangle(
            event.x, event.y, event.x, event.y, outline=COLORS["danger"], width=2
        )

    def _on_mouse_drag(self, event: tk.Event) -> None:
        if self.selection_rect_id is not None and self.drag_start_x is not None:
            self.canvas.coords(
                self.selection_rect_id,
                self.drag_start_x,
                self.drag_start_y,
                event.x,
                event.y,
            )

    def _on_mouse_up(self, event: tk.Event) -> None:
        if self.selection_rect_id is None or self.drag_start_x is None:
            return

        self.canvas.delete(self.selection_rect_id)
        self.selection_rect_id = None

        box = self._canvas_to_image_coords(
            self.drag_start_x, self.drag_start_y, event.x, event.y
        )
        self.drag_start_x = None
        self.drag_start_y = None

        if box is None:
            return

        self._push_history()
        tool = self.tool_var.get()
        if tool == "Red Box":
            self._draw_highlight_box(self.current_image, box)
            self.status_var.set(f"Drew Red Callout Box at {box}.")
        else:
            self._apply_redaction_to_image(
                self.current_image, box, self.mode_var.get(), int(self.strength_var.get())
            )
            self.status_var.set(f"Applied {self.mode_var.get()} to region {box}.")
        self._render_image()

    @staticmethod
    def _draw_highlight_box(image: Image.Image, box: tuple[int, int, int, int]) -> None:
        draw = ImageDraw.Draw(image)
        thickness = max(3, min(image.size) // 220)
        draw.rectangle(list(box), outline=(255, 59, 48), width=thickness)

    @staticmethod
    def _draw_step_badge(image: Image.Image, x: int, y: int, number: int) -> None:
        draw = ImageDraw.Draw(image)
        radius = max(16, min(image.size) // 45)
        draw.ellipse(
            [x - radius, y - radius, x + radius, y + radius],
            fill=(255, 59, 48),
            outline=(255, 255, 255),
            width=max(2, radius // 8),
        )
        text = str(number)
        try:
            font = ImageFont.truetype("/System/Library/Fonts/SFNS.ttf", int(radius * 1.15))
        except OSError:
            font = ImageFont.load_default()
        draw.text((x, y), text, fill=(255, 255, 255), font=font, anchor="mm")

    # ------------------------------------------------------------------
    # Redaction Algorithms (Shared by Manual, Auto, Batch, and Video Modes)
    # ------------------------------------------------------------------
    @staticmethod
    def _apply_redaction_to_image(
        image: Image.Image,
        box: tuple[int, int, int, int],
        mode: str,
        strength: int,
    ) -> None:
        x1, y1, x2, y2 = box
        strength = max(5, int(strength))

        if mode == "Solid Black":
            draw = ImageDraw.Draw(image)
            draw.rectangle([x1, y1, x2, y2], fill=(0, 0, 0))

        elif mode == "Gaussian Blur":
            region = image.crop((x1, y1, x2, y2))
            blurred = region.filter(ImageFilter.GaussianBlur(radius=strength))
            image.paste(blurred, (x1, y1))

        elif mode == "Pixelate":
            region = image.crop((x1, y1, x2, y2))
            reg_w, reg_h = region.size
            small_w = max(1, reg_w // strength)
            small_h = max(1, reg_h // strength)
            pixelated = region.resize(
                (small_w, small_h), Image.Resampling.NEAREST
            ).resize((reg_w, reg_h), Image.Resampling.NEAREST)
            image.paste(pixelated, (x1, y1))

    def _set_busy(self, busy: bool) -> None:
        self._is_busy = busy
        state = "disabled" if busy else "normal"
        if not busy:
            self._stop_scan_pulse()
            self.auto_nsfw_btn.configure(text="✦  Auto-Redact NSFW")
            self.auto_faces_btn.configure(text="☺  Auto-Redact Faces")
        self.auto_nsfw_btn.configure(state=state)
        self.auto_faces_btn.configure(state=state)
        self.batch_btn.configure(state=state)

    # ------------------------------------------------------------------
    # Offline NSFW & Face Auto-Detection (Unified Image + 2-Pass Video)
    # ------------------------------------------------------------------
    def _detect_nsfw_boxes(
        self,
        rgb_array: np.ndarray,
        target_classes: set[str],
        threshold: float,
    ) -> list[tuple[int, int, int, int]]:
        if self.detector is None:
            from nudenet import NudeDetector

            self.detector = NudeDetector()

        bgr_array = rgb_array[:, :, ::-1]
        img_h, img_w = bgr_array.shape[:2]

        def _scan_crop(crop: np.ndarray, ox: int, oy: int) -> list[tuple[int, int, int, int]]:
            detections = self.detector.detect(crop)
            found: list[tuple[int, int, int, int]] = []
            for det in detections:
                label = det.get("class", "")
                score = float(det.get("score", 0.0))
                if label in target_classes and score >= threshold:
                    x, y, w, h = det["box"]
                    pad_x = int(w * BOX_PADDING_RATIO)
                    pad_y = int(h * BOX_PADDING_RATIO)
                    x1 = max(0, int(x + ox - pad_x))
                    y1 = max(0, int(y + oy - pad_y))
                    x2 = min(img_w, int(x + w + ox + pad_x))
                    y2 = min(img_h, int(y + h + oy + pad_y))
                    if (x2 - x1) >= 5 and (y2 - y1) >= 5:
                        found.append((x1, y1, x2, y2))
            return found

        boxes = _scan_crop(bgr_array, 0, 0)

        # Overlapping 2x2 tile pass for low-res/small regions
        mid_x, mid_y = img_w // 2, img_h // 2
        overlap_x, overlap_y = int(img_w * 0.1), int(img_h * 0.1)
        tiles = [
            (0, 0, min(img_w, mid_x + overlap_x), min(img_h, mid_y + overlap_y)),
            (max(0, mid_x - overlap_x), 0, img_w, min(img_h, mid_y + overlap_y)),
            (0, max(0, mid_y - overlap_y), min(img_w, mid_x + overlap_x), img_h),
            (max(0, mid_x - overlap_x), max(0, mid_y - overlap_y), img_w, img_h),
        ]
        for tx1, ty1, tx2, ty2 in tiles:
            boxes.extend(_scan_crop(bgr_array[ty1:ty2, tx1:tx2], tx1, ty1))
        return boxes

    def _detect_face_boxes(self, rgb_array: np.ndarray) -> list[tuple[int, int, int, int]]:
        face_classes = {"FACE_FEMALE", "FACE_MALE"}
        threshold = float(self.confidence_var.get())
        return self._detect_nsfw_boxes(rgb_array, face_classes, threshold)

    def auto_redact_nsfw(self) -> None:
        if self.current_image is None:
            messagebox.showinfo("No Media", "Open or paste an image or video first.")
            return
        if self._is_busy:
            return

        if self.media_type == "video":
            self._run_video_auto_redact(kind="NSFW")
            return

        threshold = float(self.confidence_var.get())
        aggressive = bool(self.aggressive_var.get())
        target_classes = (
            EXPLICIT_CLASSES | COVERED_CLASSES if aggressive else EXPLICIT_CLASSES
        )
        mode_tag = "Aggressive" if aggressive else "Standard"
        rgb_array = np.array(self.current_image)

        self._set_busy(True)
        self._start_scan_pulse(self.auto_nsfw_btn, "Scanning locally")
        self.status_var.set(
            f"Running local NudeNet ({mode_tag}, conf >= {threshold:.2f})..."
        )

        def _worker() -> None:
            try:
                boxes = self._detect_nsfw_boxes(rgb_array, target_classes, threshold)
                self.root.after(0, self._on_detection_complete, "NSFW", boxes, None)
            except Exception as exc:
                self.root.after(0, self._on_detection_complete, "NSFW", [], exc)

        threading.Thread(target=_worker, daemon=True).start()

    def auto_redact_faces(self) -> None:
        if self.current_image is None:
            messagebox.showinfo("No Media", "Open or paste an image or video first.")
            return
        if self._is_busy:
            return

        if self.media_type == "video":
            self._run_video_auto_redact(kind="Faces")
            return

        rgb_array = np.array(self.current_image)
        self._set_busy(True)
        self._start_scan_pulse(self.auto_faces_btn, "Scanning faces")
        self.status_var.set("Running local NudeNet face detector...")

        def _worker() -> None:
            try:
                boxes = self._detect_face_boxes(rgb_array)
                self.root.after(0, self._on_detection_complete, "Faces", boxes, None)
            except Exception as exc:
                self.root.after(0, self._on_detection_complete, "Faces", [], exc)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_detection_complete(
        self,
        kind: str,
        boxes: list[tuple[int, int, int, int]],
        error: Exception | None,
    ) -> None:
        self._set_busy(False)

        if error is not None:
            messagebox.showerror(f"Auto-Redact {kind} Error", f"Detection failed:\n{error}")
            self.status_var.set(f"Auto-Redact {kind} failed.")
            return

        if not boxes:
            self.status_var.set(f"Auto-Redact {kind}: No regions detected.")
            return

        self._push_history()
        mode = self.mode_var.get()
        strength = int(self.strength_var.get())
        for box in boxes:
            self._apply_redaction_to_image(self.current_image, box, mode, strength)

        self._render_image()
        self.status_var.set(
            f"Auto-Redact {kind}: Redacted {len(boxes)} region(s) using {mode}."
        )

    # ------------------------------------------------------------------
    # 2-Pass Bidirectional Video Redaction (Zero-Miss for Fast Videos)
    # ------------------------------------------------------------------
    def _run_video_auto_redact(self, kind: str) -> None:
        self._pause_video()
        src_path = self.video_working_path
        if not src_path or not os.path.isfile(src_path):
            return

        mode = self.mode_var.get()
        strength = int(self.strength_var.get())
        threshold = float(self.confidence_var.get())
        aggressive = bool(self.aggressive_var.get())
        target_classes = (
            EXPLICIT_CLASSES | COVERED_CLASSES if aggressive else EXPLICIT_CLASSES
        )

        self._set_busy(True)
        target_btn = self.auto_nsfw_btn if kind == "NSFW" else self.auto_faces_btn
        self._start_scan_pulse(target_btn, "Redacting video")
        self.status_var.set(f"Video {kind} Redaction (Pass 1/2): Scanning every frame...")

        def _worker() -> None:
            cap1 = None
            cap2 = None
            writer = None
            out_tmp = None
            try:
                import cv2

                cap1 = cv2.VideoCapture(src_path)
                if not cap1.isOpened():
                    raise RuntimeError("Could not open video for scanning.")

                fps = cap1.get(cv2.CAP_PROP_FPS) or 30.0
                width = int(cap1.get(cv2.CAP_PROP_FRAME_WIDTH))
                height = int(cap1.get(cv2.CAP_PROP_FRAME_HEIGHT))
                total_frames = max(1, int(cap1.get(cv2.CAP_PROP_FRAME_COUNT)))

                # Pass 1: Scan EVERY frame (zero skipped frames)
                per_frame_boxes: list[list[tuple[int, int, int, int]]] = []
                extra_pad = 0.30  # +30% motion margin for fast-moving subjects
                idx = 0

                while True:
                    ret, bgr = cap1.read()
                    if not ret:
                        break
                    rgb = bgr[:, :, ::-1]
                    if kind == "NSFW":
                        raw_boxes = self._detect_nsfw_boxes(rgb, target_classes, threshold)
                    else:
                        raw_boxes = self._detect_face_boxes(rgb)

                    padded_boxes: list[tuple[int, int, int, int]] = []
                    for (x1, y1, x2, y2) in raw_boxes:
                        bw, bh = x2 - x1, y2 - y1
                        px, py = int(bw * extra_pad), int(bh * extra_pad)
                        padded_boxes.append(
                            (
                                max(0, x1 - px),
                                max(0, y1 - py),
                                min(width, x2 + px),
                                min(height, y2 + py),
                            )
                        )
                    per_frame_boxes.append(padded_boxes)
                    idx += 1

                    if idx % 5 == 0 or idx == total_frames:
                        pct = min(100, int((idx / total_frames) * 100))
                        self.root.after(
                            0,
                            self.status_var.set,
                            f"Video {kind} (Pass 1/2 — Scanning): {idx}/{total_frames} ({pct}%)...",
                        )

                cap1.release()
                cap1 = None

                # Bidirectional Temporal Expansion:
                # Project each detection 3 frames BACKWARD and 3 frames FORWARD
                # to eliminate both pre-entry flashes and motion-blur flickers.
                n_frames = len(per_frame_boxes)
                expanded_boxes: list[list[tuple[int, int, int, int]]] = [
                    [] for _ in range(n_frames)
                ]
                temporal_radius = 3
                for f_i, boxes in enumerate(per_frame_boxes):
                    if not boxes:
                        continue
                    start_f = max(0, f_i - temporal_radius)
                    end_f = min(n_frames - 1, f_i + temporal_radius)
                    for target_f in range(start_f, end_f + 1):
                        expanded_boxes[target_f].extend(boxes)

                # Pass 2: Render redacted preview MP4
                with tempfile.NamedTemporaryFile(suffix=".mp4", delete=False) as tf:
                    out_tmp = tf.name

                cap2 = cv2.VideoCapture(src_path)
                fourcc = cv2.VideoWriter_fourcc(*"mp4v")
                writer = cv2.VideoWriter(out_tmp, fourcc, fps, (width, height))
                if not writer.isOpened():
                    raise RuntimeError("Could not initialize MP4 writer.")

                for f_i in range(n_frames):
                    ret, bgr = cap2.read()
                    if not ret:
                        break
                    boxes = expanded_boxes[f_i]
                    if boxes:
                        pil_img = Image.fromarray(bgr[:, :, ::-1])
                        for box in boxes:
                            self._apply_redaction_to_image(pil_img, box, mode, strength)
                        out_bgr = np.array(pil_img)[:, :, ::-1]
                    else:
                        out_bgr = bgr
                    writer.write(out_bgr)

                    if (f_i + 1) % 10 == 0 or (f_i + 1) == n_frames:
                        pct = min(100, int(((f_i + 1) / n_frames) * 100))
                        self.root.after(
                            0,
                            self.status_var.set,
                            f"Video {kind} (Pass 2/2 — Rendering): {f_i + 1}/{n_frames} ({pct}%)...",
                        )

                self.root.after(0, self._on_video_redact_complete, kind, out_tmp, None)
            except Exception as exc:
                self.root.after(0, self._on_video_redact_complete, kind, None, exc)
            finally:
                if cap1 is not None:
                    cap1.release()
                if cap2 is not None:
                    cap2.release()
                if writer is not None:
                    writer.release()

        threading.Thread(target=_worker, daemon=True).start()

    def _on_video_redact_complete(
        self, kind: str, out_tmp: str | None, error: Exception | None
    ) -> None:
        self._set_busy(False)
        if error is not None or not out_tmp:
            messagebox.showerror("Video Redaction Error", f"Failed:\n{error}")
            self.status_var.set("Video redaction failed.")
            return

        self.video_temp_files.append(out_tmp)
        self._load_video_from_path(self.video_original_path, working_path=out_tmp)
        self.status_var.set(
            f"Video {kind} redaction complete! Press Play to preview or Save Redacted to export."
        )

    # ------------------------------------------------------------------
    # Batch Folder Mode (Offline, Non-Destructive, EXIF-Stripped)
    # ------------------------------------------------------------------
    def open_batch_dialog(self) -> None:
        if self._is_busy:
            return

        font_family = "SF Pro Display"
        dlg = ctk.CTkToplevel(self.root)
        dlg.title("Batch Folder Mode (Offline)")
        dlg.geometry("520x425")
        dlg.resizable(False, False)
        dlg.configure(fg_color=COLORS["bg_window"])
        dlg.transient(self.root)
        dlg.grab_set()

        self.root.update_idletasks()
        px = self.root.winfo_x() + (self.root.winfo_width() - 520) // 2
        py = self.root.winfo_y() + (self.root.winfo_height() - 425) // 2
        dlg.geometry(f"+{max(px, 40)}+{max(py, 40)}")

        do_nsfw = ctk.BooleanVar(value=True)
        do_faces = ctk.BooleanVar(value=False)

        card = ctk.CTkFrame(
            dlg,
            corner_radius=16,
            fg_color=COLORS["bg_card"],
            border_width=1,
            border_color=COLORS["border"],
        )
        card.pack(fill=tk.BOTH, expand=True, padx=16, pady=16)

        ctk.CTkLabel(
            card,
            text="Batch Process Evidence Folder",
            font=(font_family, 16, "bold"),
            text_color=COLORS["text_primary"],
        ).pack(anchor=tk.W, padx=18, pady=(16, 12))

        ctk.CTkLabel(
            card,
            text="1. Input Folder (Raw Evidence Images)",
            font=(font_family, 12, "bold"),
            text_color=COLORS["text_primary"],
        ).pack(anchor=tk.W, padx=18, pady=(0, 4))

        in_row = ctk.CTkFrame(card, fg_color="transparent")
        in_row.pack(fill=tk.X, padx=18, pady=(0, 12))

        in_entry = ctk.CTkEntry(
            in_row,
            placeholder_text="Select folder containing original screenshots...",
            width=330,
            corner_radius=9,
            border_color=COLORS["border"],
        )
        in_entry.pack(side=tk.LEFT, padx=(0, 8))

        def _browse_in() -> None:
            path = filedialog.askdirectory(title="Select Input Folder (Raw Evidence)")
            if path:
                in_entry.delete(0, tk.END)
                in_entry.insert(0, path)

        ctk.CTkButton(
            in_row,
            text="Browse",
            width=82,
            corner_radius=9,
            fg_color=COLORS["btn_ghost"],
            hover_color=COLORS["btn_ghost_hover"],
            border_width=1,
            border_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            command=_browse_in,
        ).pack(side=tk.RIGHT)

        ctk.CTkLabel(
            card,
            text="2. Output Folder (EXIF-Stripped Redacted Copies)",
            font=(font_family, 12, "bold"),
            text_color=COLORS["text_primary"],
        ).pack(anchor=tk.W, padx=18, pady=(0, 4))

        out_row = ctk.CTkFrame(card, fg_color="transparent")
        out_row.pack(fill=tk.X, padx=18, pady=(0, 14))

        out_entry = ctk.CTkEntry(
            out_row,
            placeholder_text="Select a separate destination folder...",
            width=330,
            corner_radius=9,
            border_color=COLORS["border"],
        )
        out_entry.pack(side=tk.LEFT, padx=(0, 8))

        def _browse_out() -> None:
            path = filedialog.askdirectory(title="Select Output Folder (Redacted Copies)")
            if path:
                out_entry.delete(0, tk.END)
                out_entry.insert(0, path)

        ctk.CTkButton(
            out_row,
            text="Browse",
            width=82,
            corner_radius=9,
            fg_color=COLORS["btn_ghost"],
            hover_color=COLORS["btn_ghost_hover"],
            border_width=1,
            border_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            command=_browse_out,
        ).pack(side=tk.RIGHT)

        ctk.CTkCheckBox(
            card,
            text="Auto-Redact NSFW (uses current Confidence & Aggressive settings)",
            variable=do_nsfw,
            font=(font_family, 12),
            text_color=COLORS["text_primary"],
        ).pack(anchor=tk.W, padx=18, pady=(0, 8))

        ctk.CTkCheckBox(
            card,
            text="Auto-Redact Faces (local NudeNet face classes)",
            variable=do_faces,
            font=(font_family, 12),
            text_color=COLORS["text_primary"],
        ).pack(anchor=tk.W, padx=18, pady=(0, 8))

        ctk.CTkLabel(
            card,
            text="• Always strips EXIF metadata and saves new *_redacted.png copies.",
            font=(font_family, 11),
            text_color=COLORS["text_secondary"],
        ).pack(anchor=tk.W, padx=18, pady=(4, 16))

        def _start_batch() -> None:
            in_dir = in_entry.get().strip()
            out_dir = out_entry.get().strip()
            if not in_dir or not os.path.isdir(in_dir):
                messagebox.showwarning("Batch Mode", "Select a valid input folder.", parent=dlg)
                return
            if not out_dir or not os.path.isdir(out_dir):
                messagebox.showwarning("Batch Mode", "Select a valid output folder.", parent=dlg)
                return
            if os.path.abspath(in_dir) == os.path.abspath(out_dir):
                messagebox.showwarning(
                    "OpSec Warning",
                    "Output folder must be different from the input folder to protect originals.",
                    parent=dlg,
                )
                return

            dlg.destroy()
            self._run_batch_folder(in_dir, out_dir, bool(do_nsfw.get()), bool(do_faces.get()))

        btn_row = ctk.CTkFrame(card, fg_color="transparent")
        btn_row.pack(fill=tk.X, padx=18, pady=(0, 14))
        ctk.CTkButton(
            btn_row,
            text="Cancel",
            width=92,
            height=34,
            corner_radius=10,
            fg_color=COLORS["btn_ghost"],
            hover_color=COLORS["btn_ghost_hover"],
            border_width=1,
            border_color=COLORS["border"],
            text_color=COLORS["text_primary"],
            command=dlg.destroy,
        ).pack(side=tk.LEFT)
        ctk.CTkButton(
            btn_row,
            text="Start Batch Redaction",
            width=176,
            height=34,
            corner_radius=10,
            font=(font_family, 12, "bold"),
            fg_color=COLORS["accent"],
            hover_color=COLORS["accent_hover"],
            text_color="#FFFFFF",
            command=_start_batch,
        ).pack(side=tk.RIGHT)

        self._fade_in_window(dlg, target_alpha=0.97)

    def _run_batch_folder(
        self, in_dir: str, out_dir: str, run_nsfw: bool, run_faces: bool
    ) -> None:
        files = [
            f
            for f in sorted(os.listdir(in_dir))
            if f.lower().endswith(IMAGE_EXTENSIONS)
        ]
        if not files:
            messagebox.showinfo("Batch Mode", "No supported images found in the input folder.")
            return

        mode = self.mode_var.get()
        strength = int(self.strength_var.get())
        threshold = float(self.confidence_var.get())
        aggressive = bool(self.aggressive_var.get())
        target_classes = (
            EXPLICIT_CLASSES | COVERED_CLASSES if aggressive else EXPLICIT_CLASSES
        )

        self._set_busy(True)
        self.status_var.set(f"Batch Mode: Starting 0/{len(files)} images...")

        def _worker() -> None:
            processed = 0
            total_regions = 0
            try:
                for idx, fname in enumerate(files, start=1):
                    src_path = os.path.join(in_dir, fname)
                    base = os.path.splitext(fname)[0]
                    dst_path = os.path.join(out_dir, f"{base}_redacted.png")

                    with Image.open(src_path) as raw:
                        img = raw.convert("RGB")

                    rgb_arr = np.array(img)
                    boxes: list[tuple[int, int, int, int]] = []
                    if run_nsfw:
                        boxes.extend(
                            self._detect_nsfw_boxes(rgb_arr, target_classes, threshold)
                        )
                    if run_faces:
                        boxes.extend(self._detect_face_boxes(rgb_arr))

                    for box in boxes:
                        self._apply_redaction_to_image(img, box, mode, strength)

                    clean_img = Image.fromarray(np.array(img))
                    clean_img.save(dst_path, format="PNG")

                    processed += 1
                    total_regions += len(boxes)
                    self.root.after(
                        0,
                        self.status_var.set,
                        f"Batch Mode: Processed {idx}/{len(files)} ({fname})...",
                    )

                self.root.after(
                    0, self._on_batch_complete, processed, total_regions, out_dir, None
                )
            except Exception as exc:
                self.root.after(
                    0, self._on_batch_complete, processed, total_regions, out_dir, exc
                )

        threading.Thread(target=_worker, daemon=True).start()

    def _on_batch_complete(
        self, processed: int, total_regions: int, out_dir: str, error: Exception | None
    ) -> None:
        self._set_busy(False)
        if error is not None:
            messagebox.showerror("Batch Error", f"Batch processing failed:\n{error}")
            self.status_var.set("Batch Mode failed.")
            return

        msg = f"Batch Mode complete: {processed} image(s) saved, {total_regions} region(s) redacted."
        self.status_var.set(msg)
        messagebox.showinfo("Batch Complete", f"{msg}\n\nOutput folder:\n{out_dir}")


def main() -> None:
    root = ctk.CTk()
    CTIRedactorApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()