#!/usr/bin/env python3
"""
tty-quarth.py — Terminal puzzle-shooter inspired by Konami's 1990 arcade/MSX2
classic Quarth (Block Hole). Zero external dependencies (Python 3 stdlib + curses).

MIT License. Original clean-room implementation.

Controls (1P Arcade / 1P VS CPU):
  Left / Right / A / D   Move ship horizontally
  Space / Z / Up / W     Fire block upward (tap or hold)
  Down / S               Fast-scroll blocks down (+10 pts/row)
  P / Esc                Pause / Return to title
  Q                      Quit (from pause or title)

Controls (2P Local VS):
  P1: A / D move, W / Space fire, S fast-scroll
  P2: Left / Right move, Up / Enter fire, Down fast-scroll
"""

from __future__ import annotations

import argparse
import curses
import fcntl
import json
import locale
import math
import os
import pty
import random
import select
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import time
from collections import deque
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Set, Tuple

# --------------------------------------------------------------------------
# Constants & Configuration
# --------------------------------------------------------------------------

VERSION = "1.0.0"

COLS_1P = 16       # Authentic MSX2 1P playfield width (16 columns)
COLS_VS = 12       # Authentic MSX2 2P MODE 2 playfield width (12 columns)
BOARD_ROWS = 21    # Authentic MSX2 dead-line at row 0x15 (21 rows: 0..19 blocks, 20 ship/dead-line)
DEAD_ROW = 20      # Row index where blocks touch the ship and end the game

MIN_COLS = 64
MIN_ROWS = 20

FPS = 30.0
DT = 1.0 / FPS
ESC_SEQ_WAIT_S = 0.05
MAX_TOP_SCORE = 99_999_999

LAP_ROWS = 16      # Authentic 16 rows per lap
ALL_CLEAR_LAP = 4  # Lap 4 (64 rows): Special All-Clear formation (type 2)
STAGE_END_LAP = 8  # Lap 8 (128 rows): Stage-End Boss formation (type 3)
TOTAL_STAGES = 10  # Stages 1..10, then endless loop

STAGE_THEMES: Tuple[Tuple[str, int], ...] = (
    ("SECTOR 01: NEON DOCK",      1),
    ("SECTOR 02: CYBER GRID",     2),
    ("SECTOR 03: AMBER CORE",     3),
    ("SECTOR 04: VIOLET BAY",     5),
    ("SECTOR 05: EMERALD LAB",    4),
    ("SECTOR 06: CRIMSON BAY",    6),
    ("SECTOR 07: TITANIUM VAULT", 1),
    ("SECTOR 08: PLASMA LINE",    5),
    ("SECTOR 09: ORBITAL GATE",   3),
    ("SECTOR 10: BLOCK HOLE",     6),
)

DIFFICULTY_MULT: Dict[str, float] = {
    "easy": 0.78,
    "normal": 1.00,
    "hard": 1.28,
}

# Extra-quarthy selectable ship catalog: (key, display_name, wide_uni, compact_uni, wide_ascii, compact_ascii, color_idx)
SHIP_CATALOG: Tuple[Tuple[str, str, str, str, str, str, int], ...] = (
    ("viper",    "VIC VIPER",    "◢═▲═◣", "◢▲◣", "/=^=\\", "/^\\", 1),
    ("cruiser",  "TWIN CRUISER", "╠▓▲▓╣", "▓▲▓", "[#^#]",   "#^#",   3),
    ("saucer",   "UFO SAUCER",   "◄═◉═►", "◄◉►", "<=O=>",   "<O>",   4),
    ("crab",     "MECH CRAB",    "╔╦▲╦╗", "╦▲╦", "\\/^\\/", "\\^/",  6),
    ("turret",   "SIEGE TURRET", "▄█▀█▄", "█▀█", "_|^|_",   "|^|",   5),
    ("starwing", "STAR WING",    "◄◢█◣►", "◢█◣", "</#\\>",  "/#\\",  7),
)


def resolve_ship_index(spec: str) -> int:
    s = str(spec).strip().lower()
    if s.isdigit():
        idx = int(s) - 1
        if 0 <= idx < len(SHIP_CATALOG):
            return idx
    for i, entry in enumerate(SHIP_CATALOG):
        if entry[0] == s:
            return i
    return 0


# Authentic non-rectangular formations (list of (dx, dy) offsets).
# Every formation has missing notches on the bottom/sides so shooting blocks
# upward completes solid WxH rectangles.
FORMATIONS_TIER1: Tuple[Tuple[Tuple[int, int], ...], ...] = (
    ((0, 0), (1, 0), (0, 1)),
    ((0, 0), (1, 0), (1, 1)),
    ((0, 0), (1, 0), (2, 0), (0, 1), (2, 1)),
    ((0, 0), (1, 0), (2, 0), (0, 1)),
    ((0, 0), (1, 0), (2, 0), (2, 1)),
    ((0, 0), (1, 0), (2, 0), (1, 1)),
    ((0, 0), (1, 0), (0, 1), (0, 2)),
    ((0, 0), (1, 0), (1, 1), (1, 2)),
)

FORMATIONS_TIER2: Tuple[Tuple[Tuple[int, int], ...], ...] = (
    ((0, 0), (1, 0), (2, 0), (0, 1), (2, 1), (0, 2), (2, 2)),
    ((0, 0), (1, 0), (2, 0), (0, 1), (1, 1), (0, 2)),
    ((0, 0), (1, 0), (2, 0), (1, 1), (2, 1), (2, 2)),
    ((0, 0), (1, 0), (2, 0), (3, 0), (0, 1), (3, 1)),
    ((0, 0), (1, 0), (2, 0), (3, 0), (1, 1), (2, 1)),
    ((0, 0), (1, 0), (2, 0), (3, 0), (0, 1), (1, 1), (3, 1), (0, 2)),
    ((0, 0), (1, 0), (2, 0), (0, 1), (1, 1), (2, 1), (0, 2), (2, 2)),
)

FORMATIONS_TIER3: Tuple[Tuple[Tuple[int, int], ...], ...] = (
    ((0, 0), (1, 0), (2, 0), (3, 0), (4, 0), (0, 1), (2, 1), (4, 1)),
    ((0, 0), (1, 0), (2, 0), (3, 0), (4, 0), (0, 1), (4, 1), (0, 2), (4, 2)),
    ((0, 0), (1, 0), (2, 0), (3, 0), (0, 1), (1, 1), (3, 1), (0, 2), (3, 2)),
    ((0, 0), (1, 0), (2, 0), (3, 0), (0, 1), (1, 1), (2, 1), (3, 1), (0, 2), (3, 2), (0, 3)),
    ((0, 0), (1, 0), (2, 0), (3, 0), (4, 0), (0, 1), (1, 1), (2, 1), (0, 2)),
)

VS_GARBAGE_SHAPE: Tuple[Tuple[int, int], ...] = ((0, 0), (1, 0), (0, 1))

SPECIAL_ALL_CLEAR_SHAPE: Tuple[Tuple[int, int], ...] = (
    (0, 0), (1, 0), (2, 0), (3, 0),
    (0, 1), (3, 1),
    (0, 2), (3, 2),
)

SPECIAL_STAGE_END_SHAPE: Tuple[Tuple[int, int], ...] = (
    (0, 0), (1, 0), (2, 0), (3, 0), (4, 0),
    (0, 1), (2, 1), (4, 1),
    (0, 2), (4, 2),
)

HIDDEN_CHEAT_FLAGS = ("dev", "nyaa", "lyna", "bonk", "miku", "slime", "hazel")

# --------------------------------------------------------------------------
# High-Score Persistence (Atomic, Signal-Safe, Guarded)
# --------------------------------------------------------------------------


def get_top_score_path() -> str:
    xdg = os.environ.get("XDG_DATA_HOME", "").strip()
    if xdg:
        base = xdg
    else:
        home = os.environ.get("HOME", "") or os.path.expanduser("~")
        base = os.path.join(home, ".local", "share")
    return os.path.join(base, "tty-quarth", "top_score.json")


def validate_formation(shape: Sequence[Tuple[int, int]]) -> Tuple[bool, str]:
    """Verify a formation is 4-connected, has zero upward cavities, and is not already a solid rectangle."""
    cells = set(shape)
    if len(cells) < 2:
        return False, "too few cells"
    start = next(iter(cells))
    seen = {start}
    stack = [start]
    while stack:
        cx, cy = stack.pop()
        for dx, dy in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            nb = (cx + dx, cy + dy)
            if nb in cells and nb not in seen:
                seen.add(nb)
                stack.append(nb)
    if len(seen) != len(cells):
        return False, "disconnected component"
    xs = {x for x, _ in cells}
    for x in xs:
        ys = sorted(y for cx, y in cells if cx == x)
        for y in range(ys[0], ys[-1]):
            if (x, y) not in cells:
                return False, f"enclosed upward cavity at ({x}, {y})"
    w = max(x for x, _ in cells) - min(x for x, _ in cells) + 1
    h = max(y for _, y in cells) - min(y for _, y in cells) + 1
    if len(cells) == w * h:
        return False, "already a solid rectangle"
    return True, "ok"


def clamp_top(val: object) -> int:
    if isinstance(val, bool):
        return 0
    try:
        iv = int(val)  # type: ignore[arg-type]
    except Exception:
        return 0
    return max(0, min(MAX_TOP_SCORE, iv))


def load_top_score(path: Optional[str] = None) -> int:
    pth = path or get_top_score_path()
    try:
        with open(pth, "r", encoding="utf-8") as f:
            data = json.load(f)
        raw = data.get("top_score", 0) if isinstance(data, dict) else data
        return clamp_top(raw)
    except Exception:
        return 0


def save_top_score(score: int, path: Optional[str] = None) -> bool:
    pth = path or get_top_score_path()
    tmp = f"{pth}.tmp.{os.getpid()}.{random.randint(1000, 9999)}"
    try:
        if os.path.isdir(pth) and not os.path.islink(pth):
            return False
        if os.path.islink(pth):
            target = os.path.realpath(pth)
            if not os.path.exists(pth):
                return False
            if os.path.isdir(target):
                return False
        parent = os.path.dirname(pth)
        if parent:
            os.makedirs(parent, exist_ok=True)
        existing = load_top_score(pth)
        best = max(existing, clamp_top(score))
        payload = {"top_score": best}
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(payload, f)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.replace(tmp, pth)
        return True
    except Exception:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except OSError:
            pass
        return False


# --------------------------------------------------------------------------
# 50 ms Esc CSI / SS3 Arrow Decoder
# --------------------------------------------------------------------------

KEY_UP = "UP"
KEY_DOWN = "DOWN"
KEY_LEFT = "LEFT"
KEY_RIGHT = "RIGHT"
KEY_ESC = "ESC"
KEY_ENTER = "ENTER"
KEY_SPACE = "SPACE"
KEY_TAB = "TAB"
KEY_RESIZE = "RESIZE"
KEY_EOF = "EOF"

CSI_FINAL_MAP: Dict[str, str] = {
    "A": KEY_UP,
    "B": KEY_DOWN,
    "C": KEY_RIGHT,
    "D": KEY_LEFT,
}

SS3_FINAL_MAP: Dict[str, str] = {
    "A": KEY_UP,
    "B": KEY_DOWN,
    "C": KEY_RIGHT,
    "D": KEY_LEFT,
}


class EscKeyDecoder:
    """Decodes intact and split CSI / SS3 escape sequences with a 50 ms Esc timeout.

    Works on curses getch() integers as well as synthetic byte feeds in tests.
    Ignores unknown/truncated sequences and mid-CSI resize events without
    emitting spurious bare ESC presses.
    """

    def __init__(self, esc_wait_s: float = ESC_SEQ_WAIT_S) -> None:
        self.esc_wait_s = esc_wait_s
        self._buf: List[int] = []
        self._esc_time: Optional[float] = None
        self._pending_resize: bool = False

    def reset(self) -> None:
        self._buf.clear()
        self._esc_time = None
        self._pending_resize = False

    def feed_code(self, ch: int, now: float) -> List[str]:
        out: List[str] = []
        if ch == curses.KEY_RESIZE:
            if self._buf:
                self._pending_resize = True
                return out
            return [KEY_RESIZE]

        if ch == curses.KEY_UP:
            self._flush_stale_esc(out)
            return out + [KEY_UP]
        if ch == curses.KEY_DOWN:
            self._flush_stale_esc(out)
            return out + [KEY_DOWN]
        if ch == curses.KEY_LEFT:
            self._flush_stale_esc(out)
            return out + [KEY_LEFT]
        if ch == curses.KEY_RIGHT:
            self._flush_stale_esc(out)
            return out + [KEY_RIGHT]
        if ch in (curses.KEY_ENTER, 10, 13):
            self._flush_stale_esc(out)
            return out + [KEY_ENTER]

        if not (0 <= ch <= 255):
            return out

        if self._buf:
            if ch == 27:
                self._buf = [27]
                self._esc_time = now
                return out
            self._buf.append(ch)
            return self._try_resolve(now)

        if ch == 27:
            self._buf = [27]
            self._esc_time = now
            return out

        if ch == 9:
            return [KEY_TAB]
        if ch == 32:
            return [KEY_SPACE]
        if 32 < ch < 127:
            return [chr(ch)]
        return out

    def _flush_stale_esc(self, out: List[str]) -> None:
        if self._buf == [27]:
            out.append(KEY_ESC)
        self._buf.clear()
        self._esc_time = None

    def _try_resolve(self, now: float) -> List[str]:
        out: List[str] = []
        if len(self._buf) == 2:
            b1 = self._buf[1]
            if b1 in (ord("["), ord("O")):
                return out
            self._buf.clear()
            self._esc_time = None
            if self._pending_resize:
                self._pending_resize = False
                out.append(KEY_RESIZE)
            return out

        prefix = self._buf[1]
        last = self._buf[-1]
        if prefix == ord("O"):
            ch = chr(last)
            self._buf.clear()
            self._esc_time = None
            if ch in SS3_FINAL_MAP:
                out.append(SS3_FINAL_MAP[ch])
            if self._pending_resize:
                self._pending_resize = False
                out.append(KEY_RESIZE)
            return out

        if prefix == ord("["):
            if 0x40 <= last <= 0x7E:
                ch = chr(last)
                self._buf.clear()
                self._esc_time = None
                if ch in CSI_FINAL_MAP:
                    out.append(CSI_FINAL_MAP[ch])
                if self._pending_resize:
                    self._pending_resize = False
                    out.append(KEY_RESIZE)
                return out
            if len(self._buf) > 16 or not (0x20 <= last <= 0x3F):
                self._buf.clear()
                self._esc_time = None
                if self._pending_resize:
                    self._pending_resize = False
                    out.append(KEY_RESIZE)
            return out

        self._buf.clear()
        self._esc_time = None
        return out

    def poll_timeout(self, now: float) -> List[str]:
        out: List[str] = []
        if not self._buf or self._esc_time is None:
            return out
        if (now - self._esc_time) >= self.esc_wait_s:
            if self._buf == [27]:
                out.append(KEY_ESC)
            self._buf.clear()
            self._esc_time = None
            if self._pending_resize:
                self._pending_resize = False
                out.append(KEY_RESIZE)
        return out


# --------------------------------------------------------------------------
# Data Structures
# --------------------------------------------------------------------------


@dataclass
class BlockCell:
    formation_id: int
    color_idx: int       # 1..6 palette color
    is_shot: bool = False
    special: int = 0     # 0=normal, 1=lucky/bonus, 2=all-clear, 3=stage-end
    clearing: bool = False
    owner: int = 1       # 1=P1, 2=P2 (used in 2P Co-op)


@dataclass
class Shot:
    x: int
    y: float
    color_idx: int
    owner: int = 1


@dataclass
class ClearAnim:
    cells: List[Tuple[int, int]]
    color_idx: int
    timer: float
    duration: float
    width: int
    height: int
    points: int
    special_triggered: int


@dataclass
class FloatingText:
    x: int
    y: int
    text: str
    color_idx: int
    timer: float


@dataclass
class SweepAnim:
    row: int
    timer: float
    step_time: float = 0.03
    points_earned: int = 0


def spiral_walk_cells(min_x: int, min_y: int, max_x: int, max_y: int) -> List[Tuple[int, int]]:
    """Authentic MSX2 Quarth spiral walk starting at bottom-left, going up->right->down->left."""
    order: List[Tuple[int, int]] = []
    left, right, top, bottom = min_x, max_x, min_y, max_y
    while left <= right and top <= bottom:
        for y in range(bottom, top - 1, -1):
            order.append((left, y))
        left += 1
        if left > right:
            break
        for x in range(left, right + 1):
            order.append((x, top))
        top += 1
        if top > bottom:
            break
        for y in range(top, bottom + 1):
            order.append((right, y))
        right -= 1
        if left > right:
            break
        for x in range(right, left - 1, -1):
            order.append((x, bottom))
        bottom -= 1
    return order


# --------------------------------------------------------------------------
# Core Quarth Playfield Engine
# --------------------------------------------------------------------------


class CoOpBridge:
    """Non-blocking JSONL bridge for an external P2 co-pilot bot (--2p-bridge).

    Accepts a single client over TCP (host:port / tcp://host:port) or a Unix
    domain socket path. Sends frame-state JSON lines and reads action JSON lines
    without ever blocking or crashing the game loop.
    """

    def __init__(self, target: str) -> None:
        self.target = target.strip()
        self.server: Optional[socket.socket] = None
        self.client: Optional[socket.socket] = None
        self.unix_path: Optional[str] = None
        self._rx_buf = b""
        self.connected = False
        self.last_cmd: Dict[str, object] = {}
        self._start()

    def _start(self) -> None:
        tgt = self.target
        if tgt.startswith("tcp://"):
            tgt = tgt[6:]
        try:
            if ":" in tgt and not tgt.startswith("/"):
                host, port_s = tgt.rsplit(":", 1)
                port = int(port_s)
                srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                srv.bind((host or "127.0.0.1", port))
                srv.listen(1)
                srv.setblocking(False)
                self.server = srv
            else:
                if os.path.exists(tgt):
                    try:
                        os.unlink(tgt)
                    except OSError:
                        pass
                srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                srv.bind(tgt)
                srv.listen(1)
                srv.setblocking(False)
                self.server = srv
                self.unix_path = tgt
        except OSError:
            self.server = None

    def bound_address(self) -> Optional[object]:
        if self.server is None:
            return None
        try:
            return self.server.getsockname()
        except OSError:
            return None

    def _drop_client(self) -> None:
        if self.client is not None:
            try:
                self.client.close()
            except OSError:
                pass
            self.client = None
        self.connected = False
        self._rx_buf = b""

    def _accept_if_ready(self) -> None:
        if self.server is None or self.client is not None:
            return
        try:
            conn, _ = self.server.accept()
            conn.setblocking(False)
            self.client = conn
            self.connected = True
            self._rx_buf = b""
        except BlockingIOError:
            pass
        except OSError:
            pass

    def poll_command(self) -> Optional[Dict[str, object]]:
        self._accept_if_ready()
        if self.client is None:
            return None
        try:
            chunk = self.client.recv(4096)
            if chunk == b"":
                self._drop_client()
                return None
            self._rx_buf += chunk
            if len(self._rx_buf) > 32768:
                self._rx_buf = self._rx_buf[-8192:]
        except BlockingIOError:
            pass
        except OSError:
            self._drop_client()
            return None

        cmd: Optional[Dict[str, object]] = None
        while b"\n" in self._rx_buf:
            line, self._rx_buf = self._rx_buf.split(b"\n", 1)
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line.decode("utf-8", "replace"))
                if isinstance(parsed, dict):
                    cmd = parsed
                    self.last_cmd = parsed
            except Exception:
                pass
        return cmd

    def send_state(self, state: Dict[str, object]) -> None:
        self._accept_if_ready()
        if self.client is None:
            return
        try:
            data = (json.dumps(state, separators=(",", ":")) + "\n").encode("utf-8")
            self.client.sendall(data)
        except BlockingIOError:
            pass
        except OSError:
            self._drop_client()

    def close(self) -> None:
        self._drop_client()
        if self.server is not None:
            try:
                self.server.close()
            except OSError:
                pass
            self.server = None
        if self.unix_path and os.path.exists(self.unix_path):
            try:
                os.unlink(self.unix_path)
            except OSError:
                pass


class QuarthBoard:
    """Single-field Quarth engine (16 cols for 1P/Co-op, 12 cols for VS)."""

    def __init__(
        self,
        cols: int = COLS_1P,
        rows: int = BOARD_ROWS,
        stage: int = 1,
        speed_setting: int = 0,
        difficulty: str = "normal",
        seed: Optional[int] = None,
        cheats: Optional[Set[str]] = None,
        vs_mode: bool = False,
        ship_idx: int = 0,
        coop_mode: bool = False,
        ship2_idx: int = 2,
        level_tier: int = 1,
    ) -> None:
        self.cols = cols
        self.rows = rows
        self.dead_row = rows - 1
        self.stage = max(1, stage)
        self.speed_setting = max(0, min(9, speed_setting))
        self.difficulty = difficulty if difficulty in DIFFICULTY_MULT else "normal"
        self.rng = random.Random(seed)
        self.cheats: Set[str] = set(cheats or ())
        self.vs_mode = vs_mode
        self.coop_mode = coop_mode
        self.level_tier = max(1, min(3, level_tier))
        self.ship_idx = ship_idx % len(SHIP_CATALOG)
        self.ship2_idx = ship2_idx % len(SHIP_CATALOG)

        self.grid: List[List[Optional[BlockCell]]] = [
            [None for _ in range(self.cols)] for _ in range(self.rows)
        ]
        self.ship_x: int = (self.cols // 4) if coop_mode else (self.cols // 2)
        self.ship2_x: int = max(0, min(self.cols - 1, (3 * self.cols) // 4 - 1)) if coop_mode else (self.cols // 2)
        self.shots: List[Shot] = []
        self.clear_anims: List[ClearAnim] = []
        self.floats: List[FloatingText] = []
        self.hud_callout_text: str = ""
        self.hud_callout_color: int = 3
        self.hud_callout_timer: float = 0.0
        self.sweep_anim: Optional[SweepAnim] = None

        self.score: int = 0
        self.score_p1: int = 0
        self.score_p2: int = 0
        self.rects_cleared: int = 0
        self.rects_p1: int = 0
        self.rects_p2: int = 0
        self.squares_cleared: int = 0
        self.blocks_cleared: int = 0
        self.chain: int = 0
        self.chain_timer: float = 0.0
        self.max_chain: int = 0

        self.rows_scrolled: int = 0
        self.lap: int = 0
        self.scroll_accum: float = 0.0
        self.spawn_cooldown_rows: int = 0
        self.next_formation_id: int = 1
        self.special2_spawned: bool = False
        self.special3_spawned: bool = False
        self.stage_clear_timer: float = 0.0
        self.stage_clear_banner: str = ""
        self.game_over: bool = False
        self.fire_cooldown: float = 0.0
        self.fire_cooldown2: float = 0.0
        self.fast_scroll_held: bool = False
        self.pulse_phase: float = 0.0
        self.slime_saves: int = 0

        self.vs_clear_counter: int = 0
        self.pending_garbage_out: int = 0
        self.pending_garbage_in: int = 0

        self.next_shape: Tuple[Tuple[int, int], ...] = self._pick_shape()
        self.next_color: int = self._pick_color()
        self._spawn_initial_waves()

    def _pick_color(self) -> int:
        return self.rng.randint(1, 6)

    def _pick_shape(self) -> Tuple[Tuple[int, int], ...]:
        eff_stage = ((self.stage - 1) % TOTAL_STAGES) + 1
        pool: List[Tuple[Tuple[int, int], ...]] = list(FORMATIONS_TIER1)
        if eff_stage >= 2 or self.lap >= 1 or self.level_tier >= 2:
            pool.extend(FORMATIONS_TIER2)
        if eff_stage >= 3 or self.lap >= 3 or self.level_tier >= 3:
            pool.extend(FORMATIONS_TIER3)
        fit = [s for s in pool if max(dx for dx, _ in s) + 1 <= self.cols - 2]
        return self.rng.choice(fit or list(FORMATIONS_TIER1))

    def _target_wave_count(self) -> int:
        eff_stage = ((self.stage - 1) % TOTAL_STAGES) + 1
        if self.vs_mode or self.cols <= COLS_VS:
            return 2 if (self.difficulty != "easy" or eff_stage >= 2) else 1
        if self.difficulty == "easy":
            return 2
        if self.level_tier >= 3 or eff_stage >= 3 or self.lap >= 3:
            return 3
        if self.level_tier == 2 or eff_stage >= 2 or self.lap >= 1:
            return 3 if self.rng.random() < 0.75 else 2
        return 3 if self.rng.random() < 0.45 else 2

    def _spawn_initial_waves(self) -> None:
        bands = (0, 4) if self.cols >= COLS_1P else (0, 3)
        per_band = 3 if (self.cols >= COLS_1P and self.level_tier >= 2) else 2
        for band_y in bands:
            placed_in_band = 0
            for _ in range(28):
                if placed_in_band >= per_band:
                    break
                shape = self._pick_shape() if band_y == 0 else self.rng.choice(FORMATIONS_TIER1)
                w = max(dx for dx, _ in shape) + 1
                h = max(dy for _, dy in shape) + 1
                if band_y + h >= self.dead_row - 6:
                    continue
                x0 = self.rng.randint(0, max(0, self.cols - w))
                if self._can_place(shape, x0, band_y):
                    self._place_formation(shape, x0, band_y, self._pick_color(), special=0)
                    placed_in_band += 1
        self.spawn_cooldown_rows = 2

    def current_scroll_rate(self) -> float:
        eff_stage = min(self.stage, 15)
        tier_bonus = 0.08 * (self.level_tier - 1)
        base = 0.40 + 0.06 * (eff_stage - 1) + 0.065 * self.speed_setting + 0.05 * min(self.lap, 10) + tier_bonus
        rate = base * DIFFICULTY_MULT[self.difficulty]
        if "miku" in self.cheats:
            rate *= 0.35
        elif "nyaa" in self.cheats or "bonk" in self.cheats:
            rate *= 0.65
        if self.fast_scroll_held:
            rate = max(rate * 3.8, 3.6)
        return rate

    def fire_interval(self) -> float:
        if "lyna" in self.cheats or "nyaa" in self.cheats:
            return 0.06
        return 0.11

    def move_ship(self, dx: int) -> None:
        if self.game_over or self.stage_clear_timer > 0:
            return
        self.ship_x = max(0, min(self.cols - 1, self.ship_x + dx))

    def move_ship2(self, dx: int) -> None:
        if not self.coop_mode or self.game_over or self.stage_clear_timer > 0:
            return
        self.ship2_x = max(0, min(self.cols - 1, self.ship2_x + dx))

    def fire(self) -> bool:
        if self.game_over or self.stage_clear_timer > 0:
            return False
        if self.fire_cooldown > 0:
            return False
        max_shots = 8 if ("lyna" in self.cheats or "nyaa" in self.cheats) else 5
        p1_shots = sum(1 for s in self.shots if s.owner == 1)
        if p1_shots >= max_shots:
            return False
        start_y = float(self.dead_row - 1)
        if self.grid[self.dead_row - 1][self.ship_x] is not None:
            return False
        self.shots.append(Shot(x=self.ship_x, y=start_y, color_idx=self.rng.randint(1, 6), owner=1))
        self.fire_cooldown = self.fire_interval()
        return True

    def fire2(self) -> bool:
        if not self.coop_mode or self.game_over or self.stage_clear_timer > 0:
            return False
        if self.fire_cooldown2 > 0:
            return False
        max_shots = 8 if ("lyna" in self.cheats or "nyaa" in self.cheats) else 5
        p2_shots = sum(1 for s in self.shots if s.owner == 2)
        if p2_shots >= max_shots:
            return False
        start_y = float(self.dead_row - 1)
        if self.grid[self.dead_row - 1][self.ship2_x] is not None:
            return False
        self.shots.append(Shot(x=self.ship2_x, y=start_y, color_idx=self.rng.randint(1, 6), owner=2))
        self.fire_cooldown2 = self.fire_interval()
        return True

    def export_bridge_state(self) -> Dict[str, object]:
        return {
            "mode": "coop" if self.coop_mode else "arcade",
            "stage": self.stage,
            "lap": self.lap,
            "score_p1": self.score_p1,
            "score_p2": self.score_p2,
            "team_score": self.score,
            "cols": self.cols,
            "dead_row": self.dead_row,
            "p1_x": self.ship_x,
            "p2_x": self.ship2_x,
            "game_over": self.game_over,
            "grid": [
                [0 if self.grid[y][x] is None else (2 if self.grid[y][x].is_shot else 1) for x in range(self.cols)]
                for y in range(self.dead_row)
            ],
            "shots": [[s.x, round(s.y, 2), s.owner] for s in self.shots],
        }

    def apply_bridge_command(self, cmd: Dict[str, object]) -> None:
        if not self.coop_mode or self.game_over:
            return
        act = str(cmd.get("action", "")).strip().lower()
        if act == "left":
            self.move_ship2(-1)
        elif act == "right":
            self.move_ship2(1)
        elif act == "fire":
            self.fire2()
        elif act == "pull":
            self.fast_scroll_held = True
            self.scroll_accum += 0.45
        dx = cmd.get("dx")
        if isinstance(dx, int) and dx != 0:
            self.move_ship2(-1 if dx < 0 else 1)
        if cmd.get("fire") is True:
            self.fire2()
        if cmd.get("pull") is True:
            self.fast_scroll_held = True
            self.scroll_accum += 0.45

    def _can_place(self, shape: Sequence[Tuple[int, int]], x0: int, y0: int) -> bool:
        for dx, dy in shape:
            x, y = x0 + dx, y0 + dy
            if not (0 <= x < self.cols and 0 <= y < self.dead_row):
                return False
            for nx in (x - 1, x, x + 1):
                for ny in (y - 1, y, y + 1):
                    if 0 <= nx < self.cols and 0 <= ny < self.dead_row:
                        if self.grid[ny][nx] is not None:
                            return False
        return True

    def _place_formation(
        self,
        shape: Sequence[Tuple[int, int]],
        x0: int,
        y0: int,
        color_idx: int,
        special: int = 0,
    ) -> int:
        fid = self.next_formation_id
        self.next_formation_id += 1
        for dx, dy in shape:
            x, y = x0 + dx, y0 + dy
            if 0 <= x < self.cols and 0 <= y < self.dead_row:
                self.grid[y][x] = BlockCell(
                    formation_id=fid,
                    color_idx=color_idx,
                    is_shot=False,
                    special=special,
                )
        return fid

    def _spawn_formation_at_top(self) -> None:
        special = 0
        first_shape = self.next_shape
        first_color = self.next_color

        if not self.vs_mode:
            if self.lap >= STAGE_END_LAP and not self.special3_spawned:
                special = 3
                first_shape = SPECIAL_STAGE_END_SHAPE
                first_color = 5
                self.special3_spawned = True
            elif self.lap >= ALL_CLEAR_LAP and not self.special2_spawned:
                special = 2
                first_shape = SPECIAL_ALL_CLEAR_SHAPE
                first_color = 3
                self.special2_spawned = True
            elif "hazel" in self.cheats and self.rng.random() < 0.28:
                special = 1
                first_color = 3

        target_count = 2 if special in (2, 3) else self._target_wave_count()
        placed_any = False
        max_h = 2

        for slot in range(target_count):
            if slot == 0:
                shape = first_shape
                color = first_color
                sp = special
            else:
                shape = self._pick_shape()
                color = self._pick_color()
                sp = 1 if ("hazel" in self.cheats and not self.vs_mode and self.rng.random() < 0.22) else 0

            w = max(dx for dx, _ in shape) + 1
            h = max(dy for _, dy in shape) + 1
            candidates = list(range(0, max(1, self.cols - w + 1)))
            self.rng.shuffle(candidates)
            placed_slot = False
            for x0 in candidates:
                if self._can_place(shape, x0, 0):
                    self._place_formation(shape, x0, 0, color, special=sp)
                    placed_any = True
                    placed_slot = True
                    if h > max_h:
                        max_h = h
                    if slot == 0 and sp == 0:
                        self.next_shape = self._pick_shape()
                        self.next_color = self._pick_color()
                    break
            if slot == 0 and not placed_slot:
                if special == 2:
                    self.special2_spawned = False
                elif special == 3:
                    self.special3_spawned = False
                break

        if placed_any:
            gap = 1 if self.difficulty == "easy" else 0
            self.spawn_cooldown_rows = max(1, max_h + gap)
        else:
            self.spawn_cooldown_rows = 1

    def _scroll_down_one_row(self, manual_fast: bool = False) -> None:
        danger_hit = False
        for x in range(self.cols):
            cell = self.grid[self.dead_row - 1][x]
            if cell is not None and not cell.clearing:
                danger_hit = True
                break

        if danger_hit:
            if "slime" in self.cheats:
                for ry in (self.dead_row - 1, self.dead_row - 2):
                    for x in range(self.cols):
                        if self.grid[ry][x] is not None and not self.grid[ry][x].clearing:
                            self.grid[ry][x] = None
                self.slime_saves += 1
                self.floats.append(FloatingText(self.cols // 2, self.dead_row - 2, "SLIME SHIELD!", 4, 1.0))
            elif "dev" in self.cheats:
                for x in range(self.cols):
                    if self.grid[self.dead_row - 1][x] is not None and not self.grid[self.dead_row - 1][x].clearing:
                        self.grid[self.dead_row - 1][x] = None
            else:
                for y in range(self.dead_row, 0, -1):
                    self.grid[y] = self.grid[y - 1]
                self.grid[0] = [None for _ in range(self.cols)]
                self.game_over = True
                return

        for y in range(self.dead_row - 1, 0, -1):
            self.grid[y] = self.grid[y - 1]
        self.grid[0] = [None for _ in range(self.cols)]

        for anim in self.clear_anims:
            anim.cells = [(cx, cy + 1) for (cx, cy) in anim.cells if cy + 1 < self.dead_row]

        self.rows_scrolled += 1
        self.lap = self.rows_scrolled // LAP_ROWS
        if manual_fast:
            self.score = min(MAX_TOP_SCORE, self.score + 10)

        if self.spawn_cooldown_rows > 0:
            self.spawn_cooldown_rows -= 1
        if self.spawn_cooldown_rows <= 0:
            self._spawn_formation_at_top()

        if self.vs_mode and self.pending_garbage_in > 0:
            self._apply_vs_garbage()

    def _apply_vs_garbage(self) -> None:
        to_place = min(self.pending_garbage_in, 3)
        shape = VS_GARBAGE_SHAPE
        for _ in range(to_place):
            candidates = list(range(0, self.cols - 1))
            self.rng.shuffle(candidates)
            placed = False
            for x0 in candidates:
                if self._can_place(shape, x0, 0):
                    self._place_formation(shape, x0, 0, 6, special=0)
                    self.pending_garbage_in -= 1
                    placed = True
                    break
            if not placed:
                break

    def weld_shot_at(self, x: int, y: int, color_idx: int, owner: int = 1) -> Optional[ClearAnim]:
        if not (0 <= x < self.cols and 0 <= y < self.dead_row):
            return None
        if self.grid[y][x] is not None:
            return None

        neighbor_fids: List[int] = []
        neighbor_color = color_idx
        for nx, ny in ((x, y - 1), (x, y + 1), (x - 1, y), (x + 1, y)):
            if 0 <= nx < self.cols and 0 <= ny < self.dead_row:
                nc = self.grid[ny][nx]
                if nc is not None and not nc.clearing:
                    neighbor_fids.append(nc.formation_id)
                    if ny == y - 1:
                        neighbor_color = nc.color_idx

        fid = neighbor_fids[0] if neighbor_fids else self.next_formation_id
        if not neighbor_fids:
            self.next_formation_id += 1

        self.grid[y][x] = BlockCell(
            formation_id=fid,
            color_idx=neighbor_color,
            is_shot=True,
            special=0,
            owner=owner,
        )

        # Unify formation_id across all 4-connected non-clearing cells when bridging clusters
        if len(set(neighbor_fids)) > 1:
            merge_q: deque[Tuple[int, int]] = deque([(x, y)])
            merge_seen: Set[Tuple[int, int]] = {(x, y)}
            while merge_q:
                mx, my = merge_q.popleft()
                mc = self.grid[my][mx]
                if mc is not None and not mc.clearing:
                    mc.formation_id = fid
                for nx, ny in ((mx - 1, my), (mx + 1, my), (mx, my - 1), (mx, my + 1)):
                    if 0 <= nx < self.cols and 0 <= ny < self.dead_row and (nx, ny) not in merge_seen:
                        nc = self.grid[ny][nx]
                        if nc is not None and not nc.clearing:
                            merge_seen.add((nx, ny))
                            merge_q.append((nx, ny))

        return self.check_rectangle_at(x, y, trigger_owner=owner)

    def check_rectangle_at(self, start_x: int, start_y: int, trigger_owner: int = 1) -> Optional[ClearAnim]:
        start_cell = self.grid[start_y][start_x]
        if start_cell is None or start_cell.clearing:
            return None

        visited: Set[Tuple[int, int]] = set()
        q: deque[Tuple[int, int]] = deque([(start_x, start_y)])
        visited.add((start_x, start_y))
        while q:
            cx, cy = q.popleft()
            for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                if 0 <= nx < self.cols and 0 <= ny < self.dead_row and (nx, ny) not in visited:
                    nc = self.grid[ny][nx]
                    if nc is not None and not nc.clearing:
                        visited.add((nx, ny))
                        q.append((nx, ny))

        min_x = min(cx for cx, _ in visited)
        max_x = max(cx for cx, _ in visited)
        min_y = min(cy for _, cy in visited)
        max_y = max(cy for _, cy in visited)
        w = max_x - min_x + 1
        h = max_y - min_y + 1

        if w < 2 or h < 2:
            return None
        if len(visited) != w * h:
            return None
        for cy in range(min_y, max_y + 1):
            for cx in range(min_x, max_x + 1):
                c_chk = self.grid[cy][cx]
                if c_chk is None or c_chk.clearing or (cx, cy) not in visited:
                    return None

        special_triggered = 0
        bonus_cells = 0
        dom_color = start_cell.color_idx
        for cx, cy in visited:
            c = self.grid[cy][cx]
            assert c is not None
            if c.special == 3:
                special_triggered = 3
            elif c.special == 2 and special_triggered != 3:
                special_triggered = 2
            elif c.special == 1:
                bonus_cells += 1
            if not c.is_shot:
                dom_color = c.color_idx
            c.clearing = True

        if self.chain_timer > 0:
            self.chain += 1
        else:
            self.chain = 1
        self.chain_timer = 1.8
        if self.chain > self.max_chain:
            self.max_chain = self.chain

        area = w * h
        base_pts = area * 100 + max(0, area - 4) * 25
        is_square = (w == h)
        if is_square:
            base_pts *= 2
            self.squares_cleared += 1
        chain_mult = min(5.0, 1.0 + 0.5 * (self.chain - 1))
        pts = int(round(base_pts * chain_mult))
        if bonus_cells > 0:
            pts += bonus_cells * 250
        if "bonk" in self.cheats:
            pts *= 2

        if self.coop_mode:
            if trigger_owner == 2:
                self.score_p2 = min(MAX_TOP_SCORE, self.score_p2 + pts)
                self.rects_p2 += 1
            else:
                self.score_p1 = min(MAX_TOP_SCORE, self.score_p1 + pts)
                self.rects_p1 += 1
            self.score = min(MAX_TOP_SCORE, self.score_p1 + self.score_p2)
        else:
            self.score = min(MAX_TOP_SCORE, self.score + pts)
        self.rects_cleared += 1
        self.blocks_cleared += area

        if self.vs_mode:
            self.vs_clear_counter += 1
            if area >= 9 or (self.vs_clear_counter % 2 == 0):
                self.pending_garbage_out += 1

        label = f"{w}x{h} {'SQUARE' if is_square else 'RECT'}! +{pts}"
        if self.chain >= 2:
            label = f"CHAIN x{self.chain}! +{pts}"
        if special_triggered == 2:
            label = f"ALL CLEAR! +{pts}"
        elif special_triggered == 3:
            label = f"STAGE CORE! +{pts}"
        self.floats.append(FloatingText((min_x + max_x) // 2, max(0, min_y), label, dom_color, 1.15))
        self.hud_callout_text = label
        self.hud_callout_color = dom_color
        self.hud_callout_timer = 1.6

        spiral = spiral_walk_cells(min_x, min_y, max_x, max_y)
        anim = ClearAnim(
            cells=spiral,
            color_idx=dom_color,
            timer=0.0,
            duration=0.28,
            width=w,
            height=h,
            points=pts,
            special_triggered=special_triggered,
        )
        self.clear_anims.append(anim)
        return anim

    def _finish_clear_anim(self, anim: ClearAnim) -> None:
        for cx, cy in anim.cells:
            if 0 <= cx < self.cols and 0 <= cy < self.dead_row:
                c = self.grid[cy][cx]
                if c is not None and c.clearing:
                    self.grid[cy][cx] = None

        if anim.special_triggered == 3:
            stage_bonus = self.stage * 2000
            if self.coop_mode:
                half = stage_bonus // 2
                self.score_p1 = min(MAX_TOP_SCORE, self.score_p1 + half)
                self.score_p2 = min(MAX_TOP_SCORE, self.score_p2 + (stage_bonus - half))
                self.score = min(MAX_TOP_SCORE, self.score_p1 + self.score_p2)
            else:
                self.score = min(MAX_TOP_SCORE, self.score + stage_bonus)
            self.stage_clear_banner = f"STAGE {self.stage:02d} CLEAR! +{stage_bonus}"
            self.stage_clear_timer = 1.8
            self._clear_all_cells()
            self.shots.clear()
            self.clear_anims.clear()
        elif anim.special_triggered == 2:
            self.sweep_anim = SweepAnim(row=self.dead_row - 1, timer=0.0)

    def _clear_all_cells(self) -> int:
        count = 0
        for y in range(self.dead_row):
            for x in range(self.cols):
                if self.grid[y][x] is not None:
                    self.grid[y][x] = None
                    count += 1
        return count

    def advance_stage(self) -> None:
        self.stage += 1
        self.rows_scrolled = 0
        self.lap = 0
        self.scroll_accum = 0.0
        self.special2_spawned = False
        self.special3_spawned = False
        self.stage_clear_timer = 0.0
        self.stage_clear_banner = ""
        self._clear_all_cells()
        self.shots.clear()
        self.clear_anims.clear()
        self._spawn_initial_waves()

    def _update_shots(self, dt: float) -> None:
        speed = 46.0
        remaining: List[Shot] = []
        for shot in self.shots:
            prev_row = int(math.floor(shot.y))
            shot.y -= speed * dt
            new_row = int(math.floor(shot.y))

            welded = False
            step_row = prev_row
            while step_row >= max(0, new_row):
                # Check current cell first (handles a block scrolling directly onto the shot)
                if 0 <= step_row < self.dead_row:
                    cur_cell = self.grid[step_row][shot.x]
                    if cur_cell is not None:
                        if not cur_cell.clearing:
                            weld_y = step_row + 1
                            if 0 <= weld_y < self.dead_row and self.grid[weld_y][shot.x] is None:
                                self.weld_shot_at(shot.x, weld_y, shot.color_idx, owner=shot.owner)
                        welded = True
                        break
                above = step_row - 1
                if above < 0:
                    welded = True
                    break
                above_cell = self.grid[above][shot.x]
                if above_cell is not None:
                    if above_cell.clearing:
                        welded = True
                        break
                    self.weld_shot_at(shot.x, step_row, shot.color_idx, owner=shot.owner)
                    welded = True
                    break
                step_row -= 1

            if not welded and shot.y >= 0.0:
                remaining.append(shot)
        self.shots = remaining

    def step(self, dt: float) -> None:
        if self.game_over:
            return

        self.pulse_phase += dt * 6.0
        if self.fire_cooldown > 0:
            self.fire_cooldown = max(0.0, self.fire_cooldown - dt)
        if self.fire_cooldown2 > 0:
            self.fire_cooldown2 = max(0.0, self.fire_cooldown2 - dt)
        if self.chain_timer > 0:
            self.chain_timer = max(0.0, self.chain_timer - dt)
            if self.chain_timer == 0:
                self.chain = 0

        new_floats: List[FloatingText] = []
        for ft in self.floats:
            ft.timer -= dt
            if ft.timer > 0:
                new_floats.append(ft)
        self.floats = new_floats
        if self.hud_callout_timer > 0:
            self.hud_callout_timer = max(0.0, self.hud_callout_timer - dt)
            if self.hud_callout_timer == 0:
                self.hud_callout_text = ""

        if self.stage_clear_timer > 0:
            self.stage_clear_timer -= dt
            if self.stage_clear_timer <= 0:
                self.advance_stage()
            return

        if self.sweep_anim is not None:
            self.sweep_anim.timer += dt
            while self.sweep_anim is not None and self.sweep_anim.timer >= self.sweep_anim.step_time:
                self.sweep_anim.timer -= self.sweep_anim.step_time
                ry = self.sweep_anim.row
                cleared_in_row = 0
                for x in range(self.cols):
                    if self.grid[ry][x] is not None:
                        self.grid[ry][x] = None
                        cleared_in_row += 1
                if cleared_in_row > 0:
                    pts = cleared_in_row * 100
                    self.sweep_anim.points_earned += pts
                    self.score = min(MAX_TOP_SCORE, self.score + pts)
                    self.blocks_cleared += cleared_in_row
                self.sweep_anim.row -= 1
                if self.sweep_anim.row < 0:
                    bonus = 5000
                    self.score = min(MAX_TOP_SCORE, self.score + bonus)
                    self.floats.append(
                        FloatingText(self.cols // 2, 8, f"BOARD WIPED! +{bonus}", 3, 1.4)
                    )
                    self.hud_callout_text = f"BOARD WIPED! +{bonus}"
                    self.hud_callout_color = 3
                    self.hud_callout_timer = 1.8
                    self.sweep_anim = None
                    self.spawn_cooldown_rows = 1
            return

        still_clearing: List[ClearAnim] = []
        for anim in self.clear_anims:
            anim.timer += dt
            if anim.timer >= anim.duration:
                self._finish_clear_anim(anim)
            else:
                still_clearing.append(anim)
        self.clear_anims = still_clearing

        if self.stage_clear_timer > 0 or self.sweep_anim is not None:
            return

        self._update_shots(dt)

        if not self.clear_anims:
            rate = self.current_scroll_rate()
            self.scroll_accum += rate * dt
            while self.scroll_accum >= 1.0 and not self.game_over:
                self.scroll_accum -= 1.0
                self._scroll_down_one_row(manual_fast=self.fast_scroll_held)

    def lowest_occupied_row(self) -> int:
        for y in range(self.dead_row - 1, -1, -1):
            for x in range(self.cols):
                c = self.grid[y][x]
                if c is not None and not c.clearing:
                    return y
        return -1

    def aiming_impact_row(self, col: Optional[int] = None) -> Optional[int]:
        """Return the row where a shot fired in col would weld, or None if column is empty."""
        cx = self.ship_x if col is None else col
        if not (0 <= cx < self.cols):
            return None
        for y in range(self.dead_row - 1, 0, -1):
            above = self.grid[y - 1][cx]
            if above is not None:
                if above.clearing or self.grid[y][cx] is not None:
                    return None
                return y
        return None


# --------------------------------------------------------------------------
# Smart AI Controller (for --demo and 1P VS CPU)
# --------------------------------------------------------------------------


class QuarthAI:
    """Analyzes incomplete formations, finds missing bounding-box cells, and completes rectangles."""

    def __init__(self, move_interval: float = 0.08, fire_interval: float = 0.14) -> None:
        self.move_interval = move_interval
        self.fire_interval = fire_interval
        self._move_cd = 0.0
        self._fire_cd = 0.0
        self.target_col: Optional[int] = None

    def _choose_target_column(self, board: QuarthBoard, for_p2: bool = False) -> Optional[int]:
        visited: Set[Tuple[int, int]] = set()
        components: List[Set[Tuple[int, int]]] = []
        my_x = board.ship2_x if for_p2 else board.ship_x
        for y in range(board.dead_row):
            for x in range(board.cols):
                c = board.grid[y][x]
                if c is not None and not c.clearing and (x, y) not in visited:
                    comp: Set[Tuple[int, int]] = set()
                    q = deque([(x, y)])
                    visited.add((x, y))
                    while q:
                        cx, cy = q.popleft()
                        comp.add((cx, cy))
                        for nx, ny in ((cx - 1, cy), (cx + 1, cy), (cx, cy - 1), (cx, cy + 1)):
                            if 0 <= nx < board.cols and 0 <= ny < board.dead_row and (nx, ny) not in visited:
                                nc = board.grid[ny][nx]
                                if nc is not None and not nc.clearing:
                                    visited.add((nx, ny))
                                    q.append((nx, ny))
                    components.append(comp)

        if not components:
            return None

        if for_p2 and board.coop_mode:
            components.sort(key=lambda comp: (
                -max(y for _, y in comp),
                0 if max(x for x, _ in comp) >= board.cols // 2 else 1,
                len(comp),
            ))
        else:
            components.sort(key=lambda comp: (-max(y for _, y in comp), len(comp)))

        for comp in components:
            min_x = min(x for x, _ in comp)
            max_x = max(x for x, _ in comp)
            min_y = min(y for _, y in comp)
            max_y = max(y for _, y in comp)
            if max_x == min_x:
                if max_x + 1 < board.cols:
                    max_x += 1
                else:
                    min_x = max(0, min_x - 1)
            if max_y == min_y:
                max_y = min(board.dead_row - 2, max_y + 1)

            shootable_cols: List[Tuple[int, int]] = []
            for x in range(min_x, max_x + 1):
                imp = board.aiming_impact_row(x)
                if imp is not None and min_y <= imp <= max_y:
                    shootable_cols.append((imp, x))

            if shootable_cols:
                shootable_cols.sort(key=lambda t: (
                    t[0],
                    1 if (for_p2 and board.coop_mode and t[1] == board.ship_x) else 0,
                    abs(t[1] - my_x),
                ))
                return shootable_cols[0][1]

        return None

    def step(self, board: QuarthBoard, dt: float, for_p2: bool = False) -> None:
        if board.game_over or board.stage_clear_timer > 0 or board.sweep_anim is not None:
            return
        self._move_cd = max(0.0, self._move_cd - dt)
        self._fire_cd = max(0.0, self._fire_cd - dt)

        target = self._choose_target_column(board, for_p2=for_p2)
        self.target_col = target
        if target is None:
            return

        cur_x = board.ship2_x if for_p2 else board.ship_x
        if cur_x < target and self._move_cd <= 0:
            if for_p2:
                board.move_ship2(1)
            else:
                board.move_ship(1)
            self._move_cd = self.move_interval
        elif cur_x > target and self._move_cd <= 0:
            if for_p2:
                board.move_ship2(-1)
            else:
                board.move_ship(-1)
            self._move_cd = self.move_interval
        elif cur_x == target and self._fire_cd <= 0:
            fired = board.fire2() if for_p2 else board.fire()
            if fired:
                self._fire_cd = self.fire_interval


# --------------------------------------------------------------------------
# Rendering & Theme Helpers
# --------------------------------------------------------------------------

# Iconic Konami-inspired block-art katakana "クォース" (exact 1-col-per-char Unicode,
# zero East-Asian wide-char drift, metallic gold + crisp cyan/white, NO rainbow!)
TITLE_BANNER_UNICODE: Tuple[Tuple[str, int, bool, bool], ...] = (
    ("  ███╗████████╗                              ███████████╗ ", 3, True, False),
    (" ██╔═╝╚════██╔╝   ██████████╗                ╚═══════██╔╝ ", 3, True, False),
    ("██╔╝      ██╔╝    ╚═════██╔═╝  ██████████╗         ███╔╝  ", 7, True, False),
    ("╚═╝     ███╔╝       ██████║    ██████████║       █████╚╗  ", 1, True, False),
    ("      ████╔╝      ███╔╝ ██║    ╚═════════╝     ███╔╝ ███╗ ", 1, True, False),
    ("      ╚═══╝       ╚══╝  ╚═╝                    ╚══╝  ╚══╝ ", 7, False, True),
)

TITLE_BANNER_ASCII: Tuple[Tuple[str, int, bool, bool], ...] = (
    (r"  ___  _   _  _   ___ _____ _  _ ", 3, True, False),
    (r" / _ \| | | |/_\ | _ \_   _| || |", 3, True, False),
    (r"| (_) | |_| / _ \|   / | | | __ |", 1, True, False),
    (r" \__\_\\___/_/ \_\_|_\ |_| |_||_|", 1, True, False),
)

TITLE_MODES: Tuple[Tuple[str, str], ...] = (
    ("arcade", "1 PLAYER"),
    ("coop",   "2P CO-OP"),
    ("vs_cpu", "1P VS CPU"),
    ("vs_2p",  "2P VS PLAY"),
    ("demo",   "DEMO"),
)

LEVEL_PRESETS: Tuple[Tuple[int, str, str, str, int], ...] = (
    (1, "1  NORMAL", "Classic walls",  "normal", 0),
    (2, "2  FAST",   "Brisk & dense",  "normal", 3),
    (3, "3  HYPER",  "Arcade frenzy",  "hard",   6),
)

def safe_addstr(stdscr: "curses._CursesWindow", y: int, x: int, text: str, attr: int = 0) -> None:
    try:
        h, w = stdscr.getmaxyx()
    except curses.error:
        return
    if y < 0 or y >= h or x >= w:
        return
    if x < 0:
        text = text[-x:]
        x = 0
    max_len = w - x
    if y == h - 1 and x + max_len >= w:
        max_len -= 1
    if max_len <= 0:
        return
    clipped = text[:max_len]
    if not clipped:
        return
    try:
        stdscr.addstr(y, x, clipped, attr)
    except curses.error:
        pass


class Palette:
    """Color pair manager supporting normal color, CRT phosphor green, and --no-color."""

    def __init__(self, crt: bool = False, no_color: bool = False) -> None:
        self.crt = crt
        self.no_color = no_color or (os.environ.get("NO_COLOR", "") != "")
        self.enabled = False

    def init_curses(self) -> None:
        if self.no_color or not curses.has_colors():
            self.enabled = False
            return
        try:
            curses.start_color()
            curses.use_default_colors()
            bg = curses.COLOR_BLACK if self.crt else -1
            if self.crt:
                for idx in range(1, 11):
                    curses.init_pair(idx, curses.COLOR_GREEN, bg)
            else:
                curses.init_pair(1, curses.COLOR_CYAN, bg)
                curses.init_pair(2, curses.COLOR_BLUE, bg)
                curses.init_pair(3, curses.COLOR_YELLOW, bg)
                curses.init_pair(4, curses.COLOR_GREEN, bg)
                curses.init_pair(5, curses.COLOR_MAGENTA, bg)
                curses.init_pair(6, curses.COLOR_RED, bg)
                curses.init_pair(7, curses.COLOR_WHITE, bg)
                curses.init_pair(8, curses.COLOR_BLACK, curses.COLOR_CYAN)
                curses.init_pair(9, curses.COLOR_BLACK, curses.COLOR_YELLOW)
                curses.init_pair(10, curses.COLOR_WHITE, curses.COLOR_BLUE)
            self.enabled = True
        except curses.error:
            self.enabled = False

    def attr(self, pair_idx: int, bold: bool = False, dim: bool = False, reverse: bool = False) -> int:
        a = 0
        if self.enabled:
            a |= curses.color_pair(max(1, min(10, pair_idx)))
        if bold:
            a |= curses.A_BOLD
        if dim:
            a |= curses.A_DIM
        if reverse:
            a |= curses.A_REVERSE
        return a


def draw_box(
    stdscr: "curses._CursesWindow",
    y: int,
    x: int,
    h: int,
    w: int,
    attr: int,
    ascii_mode: bool = False,
    title: str = "",
) -> None:
    if h < 2 or w < 2:
        return
    tl, tr, bl, br, hz, vt = ("+", "+", "+", "+", "-", "|") if ascii_mode else ("┌", "┐", "└", "┘", "─", "│")
    top = tl + (hz * (w - 2)) + tr
    bot = bl + (hz * (w - 2)) + br
    safe_addstr(stdscr, y, x, top, attr)
    safe_addstr(stdscr, y + h - 1, x, bot, attr)
    for ry in range(y + 1, y + h - 1):
        safe_addstr(stdscr, ry, x, vt, attr)
        safe_addstr(stdscr, ry, x + w - 1, vt, attr)
    if title and len(title) + 4 <= w:
        safe_addstr(stdscr, y, x + 2, f" {title} ", attr | curses.A_BOLD)


def draw_too_small(stdscr: "curses._CursesWindow", h: int, w: int, pal: Palette) -> None:
    stdscr.erase()
    if h <= 0 or w <= 0:
        return
    if h == 1 and w == 1:
        return
    msg1 = "TERMINAL TOO SMALL"
    msg2 = f"NEED {MIN_COLS}x{MIN_ROWS} GOT {w}x{h}"
    attr = pal.attr(3, bold=True)
    if h >= 3 and w >= 12:
        safe_addstr(stdscr, h // 2 - 1, max(0, (w - len(msg1)) // 2), msg1, attr)
        safe_addstr(stdscr, h // 2, max(0, (w - len(msg2)) // 2), msg2, pal.attr(7))
    elif h >= 2:
        safe_addstr(stdscr, 0, 0, msg1[: max(1, w)], attr)
        safe_addstr(stdscr, 1, 0, f"{w}x{h}"[: max(1, w - 1)], pal.attr(7))
    else:
        safe_addstr(stdscr, 0, 0, f"{w}x{h}", attr)


def get_ship_sprite(ship_idx: int, cell_w: int, ascii_mode: bool) -> Tuple[str, int, str]:
    """Return (sprite_str, color_idx, display_name) for the chosen extra-quarthy ship."""
    _, name, wide_u, comp_u, wide_a, comp_a, col_idx = SHIP_CATALOG[ship_idx % len(SHIP_CATALOG)]
    if cell_w >= 3:
        return (wide_a if ascii_mode else wide_u), col_idx, name
    return (comp_a if ascii_mode else comp_u), col_idx, name


# --------------------------------------------------------------------------
# Screen Renderers (Title, 1P Arcade, VS Mode)
# --------------------------------------------------------------------------


def render_title_screen(
    stdscr: "curses._CursesWindow",
    pal: Palette,
    ascii_mode: bool,
    top_score: int,
    selected_mode: int,
    start_stage: int = 1,
    start_speed: int = 0,
    difficulty: str = "normal",
    crt_mode: bool = False,
    ship_idx: int = 0,
) -> None:
    """Screen 1: Clean, iconic Konami-inspired gold & cyan splash + PLAY SELECT."""
    h, w = stdscr.getmaxyx()
    if h < MIN_ROWS or w < MIN_COLS:
        draw_too_small(stdscr, h, w, pal)
        return

    stdscr.erase()

    top_label = "TOP SCORE "
    top_val = f"{clamp_top(top_score):08d}"
    bar_total = len(top_label) + len(top_val)
    bx0 = max(0, (w - bar_total) // 2)
    safe_addstr(stdscr, 0, bx0, top_label, pal.attr(1, bold=True))
    safe_addstr(stdscr, 0, bx0 + len(top_label), top_val, pal.attr(3, bold=True))

    banner = TITLE_BANNER_ASCII if ascii_mode else TITLE_BANNER_UNICODE
    block_h = len(banner) + 1 + 1 + 1 + 1 + 1 + 1 + len(TITLE_MODES)
    y = 1 + max(1, (h - 3 - block_h) // 2)

    lw = max(len(line) for line, _, _, _ in banner)
    lx = max(0, (w - lw) // 2)
    for i, (line, c_idx, bld, dm) in enumerate(banner):
        if y + i < h - 2:
            safe_addstr(stdscr, y + i, lx, line[:w], pal.attr(c_idx, bold=bld, dim=dm))
    y += len(banner) + 1

    if ascii_mode:
        mq_l, mq_c, mq_r = "===  * * *   ", "Q U A R T H", "   * * *  ==="
    else:
        mq_l, mq_c, mq_r = "━━━  ◆ ◆ ◆   ", "Q U A R T H", "   ◆ ◆ ◆  ━━━"
    mq_full = mq_l + mq_c + mq_r
    mx = max(0, (w - len(mq_full)) // 2)
    if y < h - 2:
        safe_addstr(stdscr, y, mx, mq_l, pal.attr(1, bold=True))
        safe_addstr(stdscr, y, mx + len(mq_l), mq_c, pal.attr(3, bold=True))
        safe_addstr(stdscr, y, mx + len(mq_l) + len(mq_c), mq_r, pal.attr(1, bold=True))
    y += 2

    credit = "PRODUCED BY GROK  *  PRESENTED BY ODGERZ" if ascii_mode else "PRODUCED BY GROK  ·  PRESENTED BY ODGERZ"
    if y < h - 2:
        safe_addstr(stdscr, y, max(0, (w - len(credit)) // 2), credit[:w], pal.attr(1, bold=True))
    y += 2

    ps_hdr = "-- PLAY SELECT --" if ascii_mode else "── PLAY SELECT ──"
    if y < h - 2:
        safe_addstr(stdscr, y, max(0, (w - len(ps_hdr)) // 2), ps_hdr, pal.attr(7, dim=True))
    y += 1

    for idx, (_key, label) in enumerate(TITLE_MODES):
        if y + idx >= h - 1:
            break
        is_sel = (idx == selected_mode)
        if is_sel:
            pre = "> " if ascii_mode else "▸ "
            suf = " <" if ascii_mode else " ◂"
            row_txt = f"{pre}{label:^12}{suf}"
            rx = max(0, (w - len(row_txt)) // 2)
            safe_addstr(stdscr, y + idx, rx, row_txt, pal.attr(3, bold=True))
        else:
            row_txt = f"  {label:^12}  "
            rx = max(0, (w - len(row_txt)) // 2)
            safe_addstr(stdscr, y + idx, rx, row_txt, pal.attr(7, bold=False))

    crt_tag = "  [CRT]" if crt_mode else ""
    keybar = f"UP/DOWN:Select   ENTER:Start   D:Demo   Q:Quit{crt_tag}"
    safe_addstr(stdscr, h - 1, max(0, (w - len(keybar)) // 2), keybar[: w - 1], pal.attr(7, dim=True))


def render_setup_screen(
    stdscr: "curses._CursesWindow",
    pal: Palette,
    ascii_mode: bool,
    mode: str,
    setup_focus: int,
    setup_level: int,
    start_stage: int,
    stage_random: bool,
    ship_idx: int,
    ship2_idx: int,
    p2_ai: bool,
    crt_mode: bool = False,
) -> None:
    """Screen 2: Authentic Game Boy Quarth-inspired LEVEL / STAGE / 6-SHIP setup."""
    h, w = stdscr.getmaxyx()
    if h < MIN_ROWS or w < MIN_COLS:
        draw_too_small(stdscr, h, w, pal)
        return

    stdscr.erase()
    mode_titles = {
        "arcade": "1 PLAYER",
        "coop": "2P CO-OP",
        "vs_cpu": "1P VS CPU",
        "vs_2p": "2P VS PLAY",
    }
    m_label = mode_titles.get(mode, "1 PLAYER")
    is_2p = mode in ("coop", "vs_2p")

    panel_w = min(74, w - 2)
    ox = max(0, (w - panel_w) // 2)
    compact = (h < 23)
    total_h = 19 if compact else 22
    oy = max(0, (h - total_h) // 2)

    hdr = f"===  {m_label}  *  GAME SETUP  ===" if ascii_mode else f"━━━  {m_label}  ·  GAME SETUP  ━━━"
    safe_addstr(stdscr, oy, max(0, (w - len(hdr)) // 2), hdr[:w], pal.attr(3, bold=True))

    top_y = oy + (1 if compact else 2)
    top_h = 8 if compact else 9
    left_w = max(24, min(28, panel_w // 2 - 4))
    gap_w = 2
    right_w = panel_w - left_w - gap_w
    rx0 = ox + left_w + gap_w

    lvl_border = pal.attr(3, bold=True) if setup_focus == 0 else pal.attr(1)
    stg_border = pal.attr(3, bold=True) if setup_focus == 1 else pal.attr(1)
    shp_border = pal.attr(3, bold=True) if setup_focus == 2 else pal.attr(1)

    draw_box(stdscr, top_y, ox, top_h, left_w, lvl_border, ascii_mode=ascii_mode, title="LEVEL")
    draw_box(stdscr, top_y, rx0, top_h, right_w, stg_border, ascii_mode=ascii_mode, title="STAGE")

    for idx, (tier, lbl, desc, _diff, _spd) in enumerate(LEVEL_PRESETS):
        ly = top_y + 1 + idx * 2
        if ly >= top_y + top_h - 1:
            break
        is_sel = (setup_level == tier)
        pre = "> " if (is_sel and ascii_mode) else ("▸ " if is_sel else "  ")
        attr = pal.attr(3, bold=True) if (is_sel and setup_focus == 0) else (pal.attr(1, bold=True) if is_sel else pal.attr(7))
        safe_addstr(stdscr, ly, ox + 2, f"{pre}{lbl}"[: left_w - 4], attr)
        if ly + 1 < top_y + top_h - 1:
            safe_addstr(stdscr, ly + 1, ox + 5, desc[: left_w - 6], pal.attr(7, dim=True))

    rnd_sel = stage_random
    rnd_txt = "> RANDOM <" if (rnd_sel and ascii_mode) else ("▸ RANDOM ◂" if rnd_sel else "  RANDOM  ")
    rnd_attr = pal.attr(3, bold=True) if (rnd_sel and setup_focus == 1) else (pal.attr(1, bold=True) if rnd_sel else pal.attr(7))
    safe_addstr(stdscr, top_y + 1, rx0 + max(1, (right_w - len(rnd_txt)) // 2), rnd_txt, rnd_attr)

    grid_cols = 3
    cell_span = max(6, (right_w - 4) // grid_cols)
    gx_base = rx0 + max(2, (right_w - cell_span * grid_cols) // 2)
    row_step = 1 if compact else 2
    gy_base = top_y + 3
    for stg in range(1, 10):
        gr = (stg - 1) // 3
        gc = (stg - 1) % 3
        gy = gy_base + gr * row_step
        gx = gx_base + gc * cell_span
        if gy >= top_y + top_h - 1:
            continue
        is_sel = (not stage_random and start_stage == stg)
        if is_sel:
            token = f">{stg}<" if ascii_mode else f"▸{stg}◂"
            s_attr = pal.attr(3, bold=True) if setup_focus == 1 else pal.attr(1, bold=True)
        else:
            token = f" {stg} "
            s_attr = pal.attr(7)
        safe_addstr(stdscr, gy, gx + max(0, (cell_span - len(token)) // 2), token, s_attr)

    tray_y = top_y + top_h + (0 if compact else 1)
    tray_h = 7 if compact else 8
    draw_box(stdscr, tray_y, ox, tray_h, panel_w, shp_border, ascii_mode=ascii_mode, title="SHIP SELECT")

    slot_w = max(9, (panel_w - 2) // len(SHIP_CATALOG))
    sx_start = ox + 1 + max(0, (panel_w - 2 - slot_w * len(SHIP_CATALOG)) // 2)
    short_names = ("VIPER", "CRUISER", "SAUCER", "CRAB", "TURRET", "STARWING")

    for i in range(len(SHIP_CATALOG)):
        sx = sx_start + i * slot_w
        p1_here = (i == ship_idx)
        p2_here = (is_2p and i == ship2_idx)
        if p1_here and p2_here:
            tag, t_attr = "[1P/2P]", pal.attr(3, bold=True)
        elif p1_here:
            tag, t_attr = "[1P]", pal.attr(3 if setup_focus == 2 else 1, bold=True)
        elif p2_here:
            tag, t_attr = "[2P]", pal.attr(5, bold=True)
        else:
            tag, t_attr = "", pal.attr(7, dim=True)
        if tag:
            safe_addstr(stdscr, tray_y + 1, sx + max(0, (slot_w - len(tag)) // 2), tag[:slot_w], t_attr)

        sp_str, sp_col, _full_name = get_ship_sprite(i, 3, ascii_mode)
        sp_attr = pal.attr(sp_col, bold=(p1_here or p2_here))
        safe_addstr(stdscr, tray_y + 2, sx + max(0, (slot_w - len(sp_str)) // 2), sp_str[:slot_w], sp_attr)

        sn = short_names[i]
        sn_attr = pal.attr(3, bold=True) if (p1_here and setup_focus == 2) else (pal.attr(7, bold=True) if (p1_here or p2_here) else pal.attr(7, dim=True))
        safe_addstr(stdscr, tray_y + 3, sx + max(0, (slot_w - len(sn)) // 2), sn[:slot_w], sn_attr)

    _, _c1, name1 = get_ship_sprite(ship_idx, 3, ascii_mode)
    _, _c2, name2 = get_ship_sprite(ship2_idx, 3, ascii_mode)
    info_y = tray_y + (5 if not compact else 4)
    if info_y < tray_y + tray_h - 1:
        if mode == "coop":
            p2_tag = "AI WINGMAN" if p2_ai else "LOCAL KEYS"
            info = f"1P: {name1}   |   2P: {name2} (C:Ship)   |   P2: {p2_tag} (B:Toggle)"
        elif mode == "vs_2p":
            info = f"1P: {name1} (A/D)   |   2P: {name2} (C:Cycle P2 Ship)"
        else:
            info = f"SELECTED SHIP: {name1}   (LEFT/RIGHT to change)"
        safe_addstr(stdscr, info_y, ox + 1 + max(0, (panel_w - 2 - len(info)) // 2), info[: panel_w - 2], pal.attr(1, bold=True))

    launch_y = tray_y + tray_h + (0 if compact else 1)
    if launch_y < h - 1:
        l_txt = "> PRESS ENTER TO LAUNCH <" if ascii_mode else "▸ PRESS ENTER TO LAUNCH ◂"
        safe_addstr(stdscr, launch_y, max(0, (w - len(l_txt)) // 2), l_txt, pal.attr(3, bold=True))

    crt_tag = " [CRT]" if crt_mode else ""
    kb = f"TAB:Section  ARROWS:Select  C:Ship  ENTER:Launch  ESC:Back  Q:Quit{crt_tag}"
    safe_addstr(stdscr, h - 1, max(0, (w - len(kb)) // 2), kb[: w - 1], pal.attr(7, dim=True))


def compute_1p_layout(h: int, w: int, board_cols: int = COLS_1P, board_rows: int = BOARD_ROWS) -> Tuple[int, int, int, int]:
    """Return (cell_w, cell_h, vis_rows, hud_w) scaled proportionally to terminal size."""
    cell_h = max(1, min(3, (h - 3) // board_rows))
    vis_rows = min(board_rows, max(1, (h - 3) // cell_h))
    if w >= 140:
        hud_w = 36
    elif w >= 105:
        hud_w = 32
    else:
        hud_w = 29
    max_cw = max(2, (w - hud_w - 3) // board_cols)
    if cell_h == 1:
        if w < 80:
            target_cw = 2
        elif w < 100:
            target_cw = 3
        else:
            target_cw = 4
    elif cell_h == 2:
        target_cw = 6
    else:
        target_cw = 8
    cell_w = max(2, min(max_cw, target_cw))
    pf_w = board_cols * cell_w + 2
    if pf_w + 1 + hud_w > w:
        hud_w = max(22, w - pf_w - 1)
    return cell_w, cell_h, vis_rows, hud_w


def compute_vs_layout(h: int, w: int, board_cols: int = COLS_VS, board_rows: int = BOARD_ROWS) -> Tuple[int, int, int, int]:
    """Return (cell_w, cell_h, vis_rows, mid_w) scaled proportionally to terminal size."""
    cell_h = max(1, min(3, (h - 3) // board_rows))
    vis_rows = min(board_rows, max(1, (h - 3) // cell_h))
    target_mid = 28 if w >= 80 else max(12, w - 2 * (board_cols * 2 + 2))
    max_cw = max(2, (w - target_mid - 4) // (2 * board_cols))
    if cell_h == 1:
        target_cw = 3 if w >= 108 else 2
    elif cell_h == 2:
        target_cw = 5
    else:
        target_cw = 6
    cell_w = max(2, min(max_cw, target_cw))
    pf_w = board_cols * cell_w + 2
    mid_w = max(12, min(30, w - 2 * pf_w))
    return cell_w, cell_h, vis_rows, mid_w


def _cell_glyph(
    cell: BlockCell,
    cell_w: int,
    ascii_mode: bool,
    spiral_pos: Optional[int],
    pulse: float,
) -> Tuple[str, bool, bool]:
    """Return (glyph_str_of_len_cell_w, bold, reverse)."""
    if cell.clearing:
        ch = "*" if ascii_mode else ("█" if (spiral_pos is not None and spiral_pos % 2 == 0) else "▓")
        return ch * cell_w, True, False

    if cell.special == 2:
        sym = "*" if ascii_mode else "★"
        return sym.center(cell_w), True, True
    if cell.special == 3:
        sym = "@" if ascii_mode else "◆"
        return sym.center(cell_w), True, True
    if cell.special == 1:
        sym = "+" if ascii_mode else "✦"
        return sym.center(cell_w), True, True

    if cell.is_shot:
        if ascii_mode:
            return "#" * cell_w, True, False
        # Welded shot: lighter MSX2-style bevel (▒ edges, ▓ core) keeps it distinct
        # from normal blocks while staying flush with zero black gaps.
        if cell_w == 1:
            g = "▓"
        elif cell_w == 2:
            g = "▒▓"
        else:
            g = "▒" + "▓" * (cell_w - 2) + "▒"
        return g, True, False

    if ascii_mode:
        return "=" * cell_w, False, False
    # Normal falling block: MSX2 Quarth-style bevel (▓ edges, █ core) so every
    # column is countable at a glance, with zero black gaps between cells.
    if cell_w == 1:
        g = "█"
    elif cell_w == 2:
        g = "█▓"
    else:
        g = "▓" + "█" * (cell_w - 2) + "▓"
    return g, False, False


def _draw_paused_overlay(
    stdscr: "curses._CursesWindow",
    oy: int,
    ox: int,
    box_h: int,
    pf_w: int,
    pal: Palette,
    ascii_mode: bool,
    msg: str = "PAUSED — P: Resume  Q: Quit",
) -> None:
    """Draw a high-contrast boxed PAUSED banner centered in the playfield."""
    inner_max = max(8, pf_w - 4)
    label = f" {msg} "
    if len(label) > inner_max:
        label = " PAUSED (P/Q) "
    bw = min(pf_w - 2, len(label) + 2)
    bx = ox + max(1, (pf_w - bw) // 2)
    by = oy + max(1, box_h // 2 - 1)
    bg_attr = pal.attr(10, bold=True) if pal.enabled and not pal.crt else pal.attr(7, bold=True, reverse=True)
    for dy in range(3):
        safe_addstr(stdscr, by + dy, bx, " " * bw, bg_attr)
    draw_box(stdscr, by, bx, 3, bw, bg_attr, ascii_mode=ascii_mode)
    safe_addstr(stdscr, by + 1, bx + 1, label[: bw - 2].center(bw - 2), bg_attr)


def render_playfield(
    stdscr: "curses._CursesWindow",
    board: QuarthBoard,
    oy: int,
    ox: int,
    cell_w: int,
    vis_rows: int,
    pal: Palette,
    ascii_mode: bool,
    title: str = "",
    show_guide: bool = True,
    cell_h: int = 1,
) -> None:
    inner_w = board.cols * cell_w
    inner_h = vis_rows * cell_h
    box_w = inner_w + 2
    box_h = inner_h + 2

    lowest = board.lowest_occupied_row()
    in_danger = lowest >= board.dead_row - 4
    border_col = 6 if (in_danger and int(board.pulse_phase) % 2 == 0) else 1
    draw_box(stdscr, oy, ox, box_h, box_w, pal.attr(border_col, bold=in_danger), ascii_mode=ascii_mode, title=title)

    # Always show bottom vis_rows of the 21-row board (at 80x24, vis_rows == 21 -> 1:1!)
    row_offset = max(0, board.rows - vis_rows)

    spiral_active: Dict[Tuple[int, int], int] = {}
    for anim in board.clear_anims:
        prog = int((anim.timer / max(0.01, anim.duration)) * len(anim.cells)) + 1
        for idx, (cx, cy) in enumerate(anim.cells[:prog]):
            spiral_active[(cx, cy)] = idx

    guide_ch = ":" if ascii_mode else "·"
    if show_guide and not board.game_over:
        guide_ships = [(board.ship_x, 3)]
        if board.coop_mode:
            guide_ships.append((board.ship2_x, 5))
        for sx_col, mark_col in guide_ships:
            impact_y = board.aiming_impact_row(sx_col)
            gx = ox + 1 + sx_col * cell_w + (cell_w // 2)
            start_y = max(row_offset, (impact_y if impact_y is not None else row_offset))
            for ry in range(start_y, board.dead_row):
                if board.grid[ry][sx_col] is not None:
                    continue
                sy0 = oy + 1 + (ry - row_offset) * cell_h
                for sub in range(cell_h):
                    sy = sy0 + sub
                    if oy + 1 <= sy < oy + 1 + inner_h:
                        safe_addstr(stdscr, sy, gx, guide_ch, pal.attr(7, dim=True))
            if impact_y is not None and row_offset <= impact_y < board.dead_row:
                sy = oy + 1 + (impact_y - row_offset) * cell_h
                mark = "x" if ascii_mode else "▫"
                safe_addstr(stdscr, sy, gx, mark, pal.attr(mark_col, bold=True))

    for ry in range(row_offset, board.dead_row):
        sy0 = oy + 1 + (ry - row_offset) * cell_h
        mid_sub = (cell_h - 1) // 2
        for rx in range(board.cols):
            cell = board.grid[ry][rx]
            if cell is None:
                continue
            sx = ox + 1 + rx * cell_w
            sp = spiral_active.get((rx, ry))
            glyph, bold, rev = _cell_glyph(cell, cell_w, ascii_mode, sp, board.pulse_phase)
            if cell.clearing:
                c_attr = pal.attr(3 if sp is not None else 7, bold=True, reverse=(sp is not None))
            else:
                c_attr = pal.attr(cell.color_idx, bold=bold, reverse=rev)
            for sub in range(cell_h):
                sy = sy0 + sub
                if not (oy + 1 <= sy < oy + 1 + inner_h):
                    continue
                if cell.special in (1, 2, 3) and not cell.clearing and sub != mid_sub:
                    safe_addstr(stdscr, sy, sx, " " * cell_w, c_attr)
                else:
                    safe_addstr(stdscr, sy, sx, glyph, c_attr)

    if board.sweep_anim is not None:
        sry = board.sweep_anim.row
        if row_offset <= sry < board.dead_row:
            sy0 = oy + 1 + (sry - row_offset) * cell_h
            bar = ("=" if ascii_mode else "━") * inner_w
            for sub in range(cell_h):
                safe_addstr(stdscr, sy0 + sub, ox + 1, bar, pal.attr(3, bold=True))

    shot_ch = "^" if ascii_mode else "▲"
    for shot in board.shots:
        ry = int(round(shot.y))
        if row_offset <= ry < board.dead_row:
            sy = oy + 1 + (ry - row_offset) * cell_h + (cell_h - 1) // 2
            sx = ox + 1 + shot.x * cell_w + (cell_w // 2)
            s_attr = pal.attr(5 if (board.coop_mode and shot.owner == 2) else 7, bold=True)
            safe_addstr(stdscr, sy, sx, shot_ch, s_attr)

    # Draw dead-line & player ship(s) on DEAD_ROW, cannon muzzle aligned 1:1 with aim column even at walls!
    ship_sy = oy + 1 + (board.dead_row - row_offset) * cell_h
    if oy + 1 <= ship_sy < oy + 1 + inner_h:
        line_ch = "-" if ascii_mode else "┄"
        line_attr = pal.attr(6, bold=True) if in_danger else pal.attr(7, dim=True)
        safe_addstr(stdscr, ship_sy, ox + 1, line_ch * inner_w, line_attr)
        left_bound = ox + 1
        right_bound = ox + 1 + inner_w

        ships_to_draw: List[Tuple[int, int, Optional[int]]] = [(board.ship_x, board.ship_idx, None)]
        if board.coop_mode:
            p2_override = 5 if board.ship2_idx == board.ship_idx else None
            ships_to_draw.append((board.ship2_x, board.ship2_idx, p2_override))

        for s_col_pos, s_idx, col_override in ships_to_draw:
            ship_str, s_col, _ = get_ship_sprite(s_idx, cell_w, ascii_mode)
            muzzle_x = left_bound + s_col_pos * cell_w + (cell_w // 2)
            ideal_sx = muzzle_x - (len(ship_str) // 2)
            clip_left = max(0, left_bound - ideal_sx)
            clip_right = max(0, (ideal_sx + len(ship_str)) - right_bound)
            draw_sx = ideal_sx + clip_left
            end_idx = len(ship_str) - clip_right if clip_right > 0 else len(ship_str)
            draw_str = ship_str[clip_left:end_idx]
            ship_col = 6 if board.game_over else (col_override if col_override is not None else s_col)
            safe_addstr(stdscr, ship_sy, draw_sx, draw_str, pal.attr(ship_col, bold=True))

    if board.stage_clear_timer > 0 and board.stage_clear_banner:
        cy = oy + box_h // 2
        msg = f" {board.stage_clear_banner} "
        tx = ox + 1 + max(0, (inner_w - len(msg)) // 2)
        safe_addstr(stdscr, cy, tx, msg[:inner_w], pal.attr(10 if pal.enabled and not pal.crt else 3, bold=True, reverse=(not pal.enabled or pal.crt)))

    if board.game_over:
        cy = oy + box_h // 2
        msg = " GAME OVER "
        tx = ox + 1 + max(0, (inner_w - len(msg)) // 2)
        safe_addstr(stdscr, cy, tx, msg[:inner_w], pal.attr(6, bold=True, reverse=True))


def render_1p_screen(
    stdscr: "curses._CursesWindow",
    board: QuarthBoard,
    top_score: int,
    pal: Palette,
    ascii_mode: bool,
    paused: bool,
    demo_mode: bool,
    crt_mode: bool,
    p2_mode_label: str = "KEYS",
) -> None:
    h, w = stdscr.getmaxyx()
    if h < MIN_ROWS or w < MIN_COLS:
        draw_too_small(stdscr, h, w, pal)
        return

    stdscr.erase()
    cell_w, cell_h, vis_rows, hud_w = compute_1p_layout(h, w, board.cols, board.rows)
    pf_w = board.cols * cell_w + 2
    total_w = pf_w + 1 + hud_w
    box_h = vis_rows * cell_h + 2

    ox = max(0, (w - total_w) // 2)
    oy = max(0, (h - (box_h + 1)) // 2)

    stage_name, stage_col = STAGE_THEMES[(board.stage - 1) % TOTAL_STAGES]
    if demo_mode:
        pf_title = "DEMO MODE"
    elif board.coop_mode:
        pf_title = f"2P CO-OP · STAGE {board.stage:02d}"
    else:
        pf_title = f"STAGE {board.stage:02d}"
    render_playfield(
        stdscr, board, oy, ox, cell_w, vis_rows, pal, ascii_mode,
        title=pf_title, show_guide=True, cell_h=cell_h,
    )

    hx = ox + pf_w + 1
    hud_title = "2P CO-OP" if board.coop_mode else "TTY-QUARTH"
    draw_box(stdscr, oy, hx, box_h, hud_w, pal.attr(1), ascii_mode=ascii_mode, title=hud_title)

    iw = hud_w - 2
    y = oy + 1
    safe_addstr(stdscr, y, hx + 1, stage_name[:iw].center(iw), pal.attr(stage_col, bold=True))
    y += 1 if board.coop_mode else 2

    if board.coop_mode:
        safe_addstr(stdscr, y, hx + 2, f"1P     {board.score_p1:>12,}"[:iw - 1], pal.attr(1, bold=True))
        y += 1
        safe_addstr(stdscr, y, hx + 2, f"2P     {board.score_p2:>12,}"[:iw - 1], pal.attr(5, bold=True))
        y += 1
        safe_addstr(stdscr, y, hx + 2, f"TEAM   {board.score:>12,}"[:iw - 1], pal.attr(3, bold=True))
        y += 2
    else:
        best_live = max(top_score, board.score)
        safe_addstr(stdscr, y, hx + 2, f"SCORE  {board.score:>12,}"[:iw - 1], pal.attr(7, bold=True))
        y += 1
        safe_addstr(stdscr, y, hx + 2, f"TOP    {best_live:>12,}"[:iw - 1], pal.attr(3, bold=True))
        y += 2

    lap_capped = min(board.lap, STAGE_END_LAP)
    bar_w = max(8, min(16, iw - 10))
    filled = int(round((lap_capped / STAGE_END_LAP) * bar_w))
    fch, ech = ("#", "-") if ascii_mode else ("█", "░")
    lap_bar = fch * filled + ech * (bar_w - filled)
    safe_addstr(stdscr, y, hx + 2, f"LAP {board.lap}/{STAGE_END_LAP} [{lap_bar}]"[:iw - 1], pal.attr(4, bold=True))
    y += 1
    if board.lap < ALL_CLEAR_LAP:
        rem4 = ALL_CLEAR_LAP - board.lap
        milestone = f"L4: ALL-CLEAR ({rem4} {'lap' if rem4 == 1 else 'laps'})"
    elif board.lap < STAGE_END_LAP:
        rem8 = STAGE_END_LAP - board.lap
        milestone = f"L8: STAGE CORE ({rem8} {'lap' if rem8 == 1 else 'laps'})"
    else:
        milestone = "CLOSE CORE TO CLEAR STAGE!"
    safe_addstr(stdscr, y, hx + 2, milestone[:iw - 1], pal.attr(3))
    y += 2

    safe_addstr(stdscr, y, hx + 2, f"RECTS  {board.rects_cleared:>5}  SQ {board.squares_cleared:>4}"[:iw - 1], pal.attr(7))
    y += 1
    chain_txt = f"CHAIN  x{board.chain}" if board.chain >= 2 else "CHAIN  --"
    safe_addstr(stdscr, y, hx + 2, f"{chain_txt:<12} SPD {board.speed_setting}"[:iw - 1], pal.attr(5 if board.chain >= 2 else 7, bold=(board.chain >= 2)))
    y += 1
    _, s_col, s_name = get_ship_sprite(board.ship_idx, cell_w, ascii_mode)
    if board.coop_mode:
        safe_addstr(stdscr, y, hx + 2, f"1P:{s_name[:9]:<9} 2P:{p2_mode_label}"[:iw - 1], pal.attr(s_col, bold=True))
    else:
        safe_addstr(stdscr, y, hx + 2, f"SHIP   {s_name}"[:iw - 1], pal.attr(s_col, bold=True))
    y += 1

    # Fixed HUD callout slot (keeps spawning blocks at top of playfield 100% readable)
    if y < oy + box_h - 1:
        if board.hud_callout_text and board.hud_callout_timer > 0:
            safe_addstr(
                stdscr, y, hx + 1,
                board.hud_callout_text[:iw].center(iw),
                pal.attr(board.hud_callout_color, bold=True, reverse=True),
            )
        y += 1

    if y + 4 < oy + box_h - 1:
        safe_addstr(stdscr, y, hx + 2, "NEXT CLUSTER:", pal.attr(1, bold=True))
        y += 1
        nch = "##" if ascii_mode else "█▓"  # beveled mini-tile so preview cells stay countable
        for dx, dy in board.next_shape:
            if dy < 3 and dx < 6:
                safe_addstr(stdscr, y + dy, hx + 4 + dx * 2, nch, pal.attr(board.next_color, bold=True))
        y += 4

    if y + 3 < oy + box_h - 1:
        safe_addstr(stdscr, y, hx + 2, "MOVE: <-/-> or A/D"[:iw - 1], pal.attr(7, dim=True))
        safe_addstr(stdscr, y + 1, hx + 2, "FIRE: SPACE / Z / UP"[:iw - 1], pal.attr(7, dim=True))
        safe_addstr(stdscr, y + 2, hx + 2, "PULL: DOWN / S"[:iw - 1], pal.attr(7, dim=True))

    if paused:
        _draw_paused_overlay(stdscr, oy, ox, box_h, pf_w, pal, ascii_mode)

    mode_tag = " [DEMO]" if demo_mode else (" [CRT]" if crt_mode else "")
    if board.coop_mode:
        keybar = f" P1:A/D+W/SPC  P2:Arrows+UP/ENT  B:P2 AI  P:Pause  ESC:Title{mode_tag}"
    else:
        keybar = f" A/D:Move  SPACE/UP:Fire  DOWN:Pull  P:Pause  ESC:Title  Q:Quit{mode_tag}"
    safe_addstr(stdscr, oy + box_h, ox, keybar[:total_w - 1], pal.attr(7, bold=True))


def render_vs_screen(
    stdscr: "curses._CursesWindow",
    b1: QuarthBoard,
    b2: QuarthBoard,
    vs_cpu: bool,
    pal: Palette,
    ascii_mode: bool,
    paused: bool,
    p1_wins: int,
    p2_wins: int,
    round_winner: Optional[str] = None,
) -> None:
    h, w = stdscr.getmaxyx()
    if h < MIN_ROWS or w < MIN_COLS:
        draw_too_small(stdscr, h, w, pal)
        return

    stdscr.erase()
    cell_w, cell_h, vis_rows, mid_w = compute_vs_layout(h, w, COLS_VS, BOARD_ROWS)
    pf_w = COLS_VS * cell_w + 2
    total_w = 2 * pf_w + mid_w
    box_h = vis_rows * cell_h + 2

    ox = max(0, (w - total_w) // 2)
    oy = max(0, (h - (box_h + 1)) // 2)

    render_playfield(stdscr, b1, oy, ox, cell_w, vis_rows, pal, ascii_mode, title="PLAYER 1", cell_h=cell_h)
    render_playfield(stdscr, b2, oy, ox + pf_w + mid_w, cell_w, vis_rows, pal, ascii_mode, title=("CPU" if vs_cpu else "PLAYER 2"), cell_h=cell_h)

    mx = ox + pf_w
    draw_box(stdscr, oy, mx, box_h, mid_w, pal.attr(3), ascii_mode=ascii_mode, title="VS")
    iw = mid_w - 2
    compact = (iw < 16)
    opp = "CPU" if vs_cpu else "P2"
    y = oy + 2

    if compact:
        safe_addstr(stdscr, y, mx + 1, f"{p1_wins}-{p2_wins} {opp}"[:iw].center(iw), pal.attr(3, bold=True))
        y += 2
        safe_addstr(stdscr, y, mx + 1, f"1:{b1.score:>7,}"[:iw], pal.attr(1, bold=True))
        y += 1
        safe_addstr(stdscr, y, mx + 1, f"2:{b2.score:>7,}"[:iw], pal.attr(5, bold=True))
        y += 2
        safe_addstr(stdscr, y, mx + 1, f"R {b1.rects_cleared}v{b2.rects_cleared}"[:iw].center(iw), pal.attr(7))
        y += 2
        if y + 2 < oy + box_h - 1:
            safe_addstr(stdscr, y, mx + 1, "P1:AD W S"[:iw].center(iw), pal.attr(7, dim=True))
            safe_addstr(stdscr, y + 1, mx + 1, ("VS CPU" if vs_cpu else "P2:LR ^ v")[:iw].center(iw), pal.attr(4 if vs_cpu else 7, dim=(not vs_cpu)))
    else:
        safe_addstr(stdscr, y, mx + 1, f"P1 {p1_wins} - {p2_wins} {opp}"[:iw].center(iw), pal.attr(3, bold=True))
        y += 2
        safe_addstr(stdscr, y, mx + 2, f"P1: {b1.score:>9,}"[:iw - 1], pal.attr(1, bold=True))
        y += 1
        safe_addstr(stdscr, y, mx + 2, f"{opp}: {b2.score:>9,}"[:iw - 1], pal.attr(5, bold=True))
        y += 2
        safe_addstr(stdscr, y, mx + 2, f"RECTS {b1.rects_cleared} vs {b2.rects_cleared}"[:iw - 1], pal.attr(7))
        y += 2
        if y + 4 < oy + box_h - 1:
            safe_addstr(stdscr, y, mx + 2, "P1: A/D W/SPC S"[:iw - 1], pal.attr(7, dim=True))
            if not vs_cpu:
                safe_addstr(stdscr, y + 1, mx + 2, "P2: L/R UP/ENT DN"[:iw - 1], pal.attr(7, dim=True))
            else:
                safe_addstr(stdscr, y + 1, mx + 2, "VS CPU MODE"[:iw - 1], pal.attr(4))

    if b1.game_over or b2.game_over or round_winner is not None:
        if round_winner == "p1":
            winner = "P1 WINS!"
        elif round_winner == "p2":
            winner = f"{opp} WINS!"
        elif round_winner == "draw":
            winner = "DRAW!"
        else:
            winner = "DRAW!" if (b1.game_over and b2.game_over) else ("P1 WINS!" if b2.game_over else f"{opp} WINS!")
        win_attr = pal.attr(10, bold=True) if pal.enabled and not pal.crt else pal.attr(3, bold=True, reverse=True)
        safe_addstr(stdscr, oy + box_h // 2, mx + 1, winner[:iw].center(iw), win_attr)
    elif paused:
        p_attr = pal.attr(10, bold=True) if pal.enabled and not pal.crt else pal.attr(7, bold=True, reverse=True)
        safe_addstr(stdscr, oy + box_h // 2, mx + 1, "PAUSED"[:iw].center(iw), p_attr)

    keybar = " P:Pause  R:Rematch  ESC:Title  Q:Quit"
    safe_addstr(stdscr, oy + box_h, ox, keybar[:total_w - 1], pal.attr(7, bold=True))


# --------------------------------------------------------------------------
# CLI Argument Parsing
# --------------------------------------------------------------------------


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    ship_names = ", ".join(entry[0] for entry in SHIP_CATALOG)
    parser = argparse.ArgumentParser(
        prog="tty-quarth.py",
        description="TTY-QUARTH — Terminal puzzle-shooter inspired by Konami's 1990 classic Quarth.",
    )
    parser.add_argument("--crt", "--phosphor", dest="crt", action="store_true",
                        help="Monochrome green CRT phosphor display mode")
    parser.add_argument("--ascii", action="store_true",
                        help="Use pure ASCII characters (no Unicode box/block glyphs)")
    parser.add_argument("--no-color", action="store_true",
                        help="Disable terminal colors")
    parser.add_argument("--demo", action="store_true",
                        help="Launch AI attract mode (does not save high scores)")
    parser.add_argument("--mode", choices=("arcade", "coop", "vs_cpu", "vs_2p"), default="arcade",
                        help="Initial game mode (default: arcade)")
    parser.add_argument("--2p", "--2P", "--coop", dest="coop", action="store_true",
                        help="Launch 2P Co-op shared-board Tag Match (does not save 1P high scores)")
    parser.add_argument("--p2-ai", dest="p2_ai", action="store_true",
                        help="Enable AI wingman for Player 2 in 2P Co-op (toggleable in-game with B)")
    parser.add_argument("--2p-bridge", dest="bridge", type=str, default=None, metavar="TARGET",
                        help="Optional JSONL co-pilot bot bridge for P2 (TCP host:port or Unix socket path)")
    parser.add_argument("--ship", default="viper",
                        help=f"Select ship style by name or 1..{len(SHIP_CATALOG)} ({ship_names})")
    def _int_range(lo: int, hi: int, name: str):
        def _parse(val: str) -> int:
            try:
                iv = int(val)
            except ValueError:
                raise argparse.ArgumentTypeError(f"{name} must be an integer in {lo}..{hi}")
            if not (lo <= iv <= hi):
                raise argparse.ArgumentTypeError(f"{name} must be between {lo} and {hi} (got {iv})")
            return iv
        return _parse

    parser.add_argument("--level", type=_int_range(1, TOTAL_STAGES, "--level"), default=1,
                        help="Starting stage 1..10 (default: 1)")
    parser.add_argument("--speed", type=_int_range(0, 9, "--speed"), default=0,
                        help="Starting speed 0..9 (default: 0)")
    parser.add_argument("--difficulty", choices=("easy", "normal", "hard"), default="normal",
                        help="Difficulty preset (default: normal)")
    parser.add_argument("--seed", type=int, default=None,
                        help="Optional deterministic RNG seed")
    parser.add_argument("--self-test", action="store_true",
                        help="Run built-in automated verification suite and exit")
    parser.add_argument("--version", action="version", version=f"tty-quarth {VERSION}")

    for flag in HIDDEN_CHEAT_FLAGS:
        parser.add_argument(f"--{flag}", dest=f"cheat_{flag}", action="store_true", help=argparse.SUPPRESS)

    return parser.parse_args(argv)


def active_cheats(args: argparse.Namespace) -> Set[str]:
    return {flag for flag in HIDDEN_CHEAT_FLAGS if getattr(args, f"cheat_{flag}", False)}


def can_save_high_score(args: argparse.Namespace, mode: str, demo_active: bool) -> bool:
    if args.self_test or args.demo or demo_active:
        return False
    if mode in ("vs_2p", "coop"):
        return False
    if getattr(args, "coop", False) or getattr(args, "p2_ai", False) or getattr(args, "bridge", None):
        return False
    if active_cheats(args):
        return False
    return True


# --------------------------------------------------------------------------
# Main Curses Application Loop
# --------------------------------------------------------------------------


class QuarthApp:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        self.cheats = active_cheats(args)
        self.pal = Palette(crt=args.crt, no_color=args.no_color)
        self.decoder = EscKeyDecoder(ESC_SEQ_WAIT_S)
        self.top_score = load_top_score()
        self.best_session_score = 0
        self.should_exit = False

        self.mode_list = tuple(k for k, _ in TITLE_MODES)
        init_mode = "coop" if (getattr(args, "coop", False) or getattr(args, "p2_ai", False) or getattr(args, "bridge", None)) else args.mode
        self.selected_mode_idx = self.mode_list.index(init_mode) if init_mode in self.mode_list else 0
        self.start_stage = max(1, min(TOTAL_STAGES, args.level))
        self.start_speed = max(0, min(9, args.speed))
        self.difficulty = args.difficulty
        self.ship_idx = resolve_ship_index(args.ship)
        self.ship2_idx = (self.ship_idx + 2) % len(SHIP_CATALOG)
        self.p2_ai = bool(getattr(args, "p2_ai", False))
        self.bridge: Optional[CoOpBridge] = CoOpBridge(args.bridge) if getattr(args, "bridge", None) else None

        self.setup_focus = 0
        self.setup_level = 3 if args.difficulty == "hard" else (2 if args.speed >= 3 else 1)
        self.setup_stage_random = False
        self._cli_speed_explicit = (args.speed != 0)
        self._cli_diff_explicit = (args.difficulty != "normal")

        direct_play = bool(args.demo or init_mode != "arcade")
        self.state = "PLAY" if direct_play else "TITLE"
        self.demo_active = bool(args.demo)
        self.board_is_demo = bool(args.demo)
        self.active_mode = init_mode
        self.paused = False

        self.board: Optional[QuarthBoard] = None
        self.board2: Optional[QuarthBoard] = None
        self.ai1: Optional[QuarthAI] = None
        self.ai2: Optional[QuarthAI] = None
        self.p1_wins = 0
        self.p2_wins = 0
        self.round_winner: Optional[str] = None

        if self.state == "PLAY":
            self._start_game(self.active_mode, demo=self.demo_active)

    def _effective_stage_speed_diff(self) -> Tuple[int, int, str]:
        stage = random.randint(1, 9) if self.setup_stage_random else max(1, min(TOTAL_STAGES, self.start_stage))
        preset = LEVEL_PRESETS[max(0, min(len(LEVEL_PRESETS) - 1, self.setup_level - 1))]
        diff = self.difficulty if self._cli_diff_explicit else preset[3]
        spd = self.start_speed if self._cli_speed_explicit else preset[4]
        return stage, spd, diff

    def _start_game(self, mode: str, demo: bool = False) -> None:
        self.active_mode = mode
        self.demo_active = demo
        self.board_is_demo = demo
        self.round_winner = None
        self.paused = False
        self.state = "PLAY"
        stage, spd, diff = self._effective_stage_speed_diff()
        if mode == "arcade":
            self.board = QuarthBoard(
                cols=COLS_1P,
                stage=stage,
                speed_setting=spd,
                difficulty=diff,
                seed=self.args.seed,
                cheats=self.cheats,
                vs_mode=False,
                ship_idx=self.ship_idx,
                level_tier=self.setup_level,
            )
            self.board2 = None
            self.ai1 = QuarthAI(move_interval=0.07, fire_interval=0.12) if demo else None
            self.ai2 = None
        elif mode == "coop":
            self.board = QuarthBoard(
                cols=COLS_1P,
                stage=stage,
                speed_setting=spd,
                difficulty=diff,
                seed=self.args.seed,
                cheats=self.cheats,
                vs_mode=False,
                ship_idx=self.ship_idx,
                coop_mode=True,
                ship2_idx=self.ship2_idx,
                level_tier=self.setup_level,
            )
            self.board2 = None
            self.ai1 = QuarthAI(move_interval=0.07, fire_interval=0.12) if demo else None
            self.ai2 = QuarthAI(move_interval=0.09, fire_interval=0.14)
        else:
            s1 = self.args.seed
            s2 = (self.args.seed + 1) if self.args.seed is not None else None
            self.board = QuarthBoard(
                cols=COLS_VS,
                stage=stage,
                speed_setting=spd,
                difficulty=diff,
                seed=s1,
                cheats=self.cheats,
                vs_mode=True,
                ship_idx=self.ship_idx,
                level_tier=self.setup_level,
            )
            self.board2 = QuarthBoard(
                cols=COLS_VS,
                stage=stage,
                speed_setting=spd,
                difficulty=diff,
                seed=s2,
                cheats=set(),
                vs_mode=True,
                ship_idx=self.ship2_idx,
                level_tier=self.setup_level,
            )
            self.ai1 = QuarthAI(move_interval=0.07, fire_interval=0.12) if demo else None
            self.ai2 = QuarthAI(move_interval=0.10, fire_interval=0.16) if (mode == "vs_cpu" or demo) else None

    def current_saveable_score(self) -> int:
        cur = self.best_session_score
        if (
            self.board is not None
            and not self.board_is_demo
            and can_save_high_score(self.args, self.active_mode, self.demo_active)
        ):
            cur = max(cur, self.board.score)
        return cur

    def persist_if_allowed(self) -> None:
        if not can_save_high_score(self.args, self.active_mode, self.demo_active):
            return
        sc = self.current_saveable_score()
        if sc > 0 and sc > self.top_score:
            if save_top_score(sc):
                self.top_score = sc
        elif sc > 0:
            if not os.path.exists(get_top_score_path()):
                if save_top_score(sc):
                    self.top_score = max(self.top_score, sc)

    def _read_keys(self, stdscr: "curses._CursesWindow", now: float) -> List[str]:
        keys: List[str] = []
        while True:
            ch = stdscr.getch()
            if ch == -1:
                break
            keys.extend(self.decoder.feed_code(ch, now))
        keys.extend(self.decoder.poll_timeout(now))
        return keys

    def _check_stdin_eof(self) -> bool:
        try:
            fd = sys.stdin.fileno()
            if hasattr(select, "poll"):
                p = select.poll()
                p.register(fd, select.POLLHUP | select.POLLERR)
                ev = p.poll(0)
                if ev and (ev[0][1] & (select.POLLHUP | select.POLLERR)):
                    return True
        except Exception:
            return False
        return False

    def _handle_title_keys(self, keys: List[str]) -> None:
        for k in keys:
            if k in ("q", "Q", KEY_ESC):
                self.should_exit = True
                return
            elif k in (KEY_UP, "w", "W"):
                self.selected_mode_idx = (self.selected_mode_idx - 1) % len(self.mode_list)
            elif k in (KEY_DOWN, "s", "S"):
                self.selected_mode_idx = (self.selected_mode_idx + 1) % len(self.mode_list)
            elif k in ("d", "D"):
                self._start_game("arcade", demo=True)
                return
            elif k in (KEY_ENTER, KEY_SPACE):
                chosen = self.mode_list[self.selected_mode_idx]
                if chosen == "demo":
                    self._start_game("arcade", demo=True)
                else:
                    self.active_mode = chosen
                    self.setup_focus = 0
                    self.state = "SETUP"
                return

    def _handle_setup_keys(self, keys: List[str]) -> None:
        is_2p = self.active_mode in ("coop", "vs_2p")
        for k in keys:
            if k in ("q", "Q"):
                self.should_exit = True
                return
            elif k == KEY_ESC:
                self.state = "TITLE"
                return
            elif k == KEY_TAB:
                self.setup_focus = (self.setup_focus + 1) % 3
            elif k in (KEY_ENTER, KEY_SPACE):
                self._start_game(self.active_mode, demo=False)
                return
            elif k in ("b", "B") and self.active_mode == "coop":
                self.p2_ai = not self.p2_ai
            elif k in ("c", "C"):
                if is_2p:
                    self.ship2_idx = (self.ship2_idx + 1) % len(SHIP_CATALOG)
                else:
                    self.ship_idx = (self.ship_idx + 1) % len(SHIP_CATALOG)
            elif self.setup_focus == 0:
                if k in (KEY_UP, "w", "W"):
                    self.setup_level = max(1, self.setup_level - 1)
                    self._cli_speed_explicit = False
                    self._cli_diff_explicit = False
                elif k in (KEY_DOWN, "s", "S"):
                    if self.setup_level < 3:
                        self.setup_level += 1
                        self._cli_speed_explicit = False
                        self._cli_diff_explicit = False
                    else:
                        self.setup_focus = 2
                elif k in (KEY_RIGHT, "d", "D"):
                    self.setup_focus = 1
            elif self.setup_focus == 1:
                if k in (KEY_LEFT, "a", "A"):
                    if self.setup_stage_random or (self.start_stage - 1) % 3 == 0:
                        self.setup_focus = 0
                    else:
                        self.start_stage -= 1
                elif k in (KEY_RIGHT, "d", "D"):
                    if self.setup_stage_random:
                        self.setup_stage_random = False
                        self.start_stage = 1
                    elif (self.start_stage - 1) % 3 < 2 and self.start_stage < 9:
                        self.start_stage += 1
                elif k in (KEY_UP, "w", "W"):
                    if not self.setup_stage_random:
                        if self.start_stage <= 3:
                            self.setup_stage_random = True
                        else:
                            self.start_stage -= 3
                elif k in (KEY_DOWN, "s", "S"):
                    if self.setup_stage_random:
                        self.setup_stage_random = False
                        self.start_stage = max(1, min(3, self.start_stage if self.start_stage <= 3 else 1))
                    elif self.start_stage <= 6:
                        self.start_stage += 3
                    else:
                        self.setup_focus = 2
            elif self.setup_focus == 2:
                if k in (KEY_LEFT, "a", "A"):
                    self.ship_idx = (self.ship_idx - 1) % len(SHIP_CATALOG)
                elif k in (KEY_RIGHT, "d", "D"):
                    self.ship_idx = (self.ship_idx + 1) % len(SHIP_CATALOG)
                elif k in (KEY_UP, "w", "W"):
                    self.setup_focus = 0

    def _handle_play_keys(self, keys: List[str]) -> None:
        assert self.board is not None
        self.board.fast_scroll_held = False
        if self.board2 is not None:
            self.board2.fast_scroll_held = False

        for k in keys:
            if k == KEY_RESIZE:
                if hasattr(curses, "update_lines_cols"):
                    try:
                        curses.update_lines_cols()
                    except curses.error:
                        pass
                continue
            if k in ("p", "P"):
                self.paused = not self.paused
                continue
            if k == KEY_ESC:
                self.persist_if_allowed()
                if self.demo_active and self.args.demo:
                    self.should_exit = True
                else:
                    self.state = "TITLE"
                    self.demo_active = False
                    self.board_is_demo = False
                    self.paused = False
                    self.board = None
                    self.board2 = None
                    self.ai1 = None
                    self.ai2 = None
                    self.round_winner = None
                return
            if k in ("q", "Q"):
                if self.paused or self.board.game_over or (self.board2 is not None and self.board2.game_over) or self.demo_active:
                    self.persist_if_allowed()
                    self.should_exit = True
                    return

            if self.paused:
                continue

            if self.board.game_over or (self.board2 is not None and self.board2.game_over):
                if k in ("r", "R", KEY_ENTER, KEY_SPACE):
                    self.persist_if_allowed()
                    self._start_game(self.active_mode, demo=self.demo_active)
                    return
                continue

            if self.demo_active:
                continue

            if "dev" in self.cheats and k in ("n", "N") and self.active_mode == "arcade":
                self.board.advance_stage()
                continue

            if self.active_mode == "coop":
                if k in ("b", "B"):
                    self.p2_ai = not self.p2_ai
                elif k in ("a", "A"):
                    self.board.move_ship(-1)
                elif k in ("d", "D"):
                    self.board.move_ship(1)
                elif k in ("w", "W", KEY_SPACE):
                    self.board.fire()
                elif k in ("s", "S"):
                    self.board.fast_scroll_held = True
                    self.board.scroll_accum += 0.45
                elif not self.p2_ai and (self.bridge is None or not self.bridge.connected):
                    if k == KEY_LEFT:
                        self.board.move_ship2(-1)
                    elif k == KEY_RIGHT:
                        self.board.move_ship2(1)
                    elif k in (KEY_UP, KEY_ENTER, "j", "J", "k", "K"):
                        self.board.fire2()
                    elif k == KEY_DOWN:
                        self.board.fast_scroll_held = True
                        self.board.scroll_accum += 0.45
            elif self.active_mode == "vs_2p" and self.board2 is not None:
                if k in ("a", "A"):
                    self.board.move_ship(-1)
                elif k in ("d", "D"):
                    self.board.move_ship(1)
                elif k in ("w", "W", KEY_SPACE):
                    self.board.fire()
                elif k in ("s", "S"):
                    self.board.fast_scroll_held = True
                    self.board.scroll_accum += 0.45
                elif k == KEY_LEFT:
                    self.board2.move_ship(-1)
                elif k == KEY_RIGHT:
                    self.board2.move_ship(1)
                elif k in (KEY_UP, KEY_ENTER):
                    self.board2.fire()
                elif k == KEY_DOWN:
                    self.board2.fast_scroll_held = True
                    self.board2.scroll_accum += 0.45
            else:
                if k in (KEY_LEFT, "a", "A"):
                    self.board.move_ship(-1)
                elif k in (KEY_RIGHT, "d", "D"):
                    self.board.move_ship(1)
                elif k in (KEY_SPACE, KEY_UP, "w", "W", "z", "Z"):
                    self.board.fire()
                elif k in (KEY_DOWN, "s", "S"):
                    self.board.fast_scroll_held = True
                    self.board.scroll_accum += 0.45

    def run(self, stdscr: "curses._CursesWindow") -> None:
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        stdscr.nodelay(True)
        stdscr.keypad(True)
        self.pal.init_curses()

        last = time.monotonic()
        while not self.should_exit:
            now = time.monotonic()
            dt = min(0.1, max(0.0, now - last))
            last = now

            if self._check_stdin_eof():
                self.should_exit = True
                break

            keys = self._read_keys(stdscr, now)
            if self.state == "TITLE":
                self._handle_title_keys(keys)
                if self.should_exit:
                    break
                if self.state == "SETUP":
                    render_setup_screen(
                        stdscr, self.pal, self.args.ascii, self.active_mode,
                        self.setup_focus, self.setup_level, self.start_stage,
                        self.setup_stage_random, self.ship_idx, self.ship2_idx,
                        self.p2_ai, self.args.crt,
                    )
                elif self.state == "PLAY" and self.board is not None:
                    render_1p_screen(
                        stdscr, self.board, self.top_score, self.pal,
                        self.args.ascii, self.paused, self.demo_active, self.args.crt,
                    )
                else:
                    render_title_screen(
                        stdscr, self.pal, self.args.ascii, self.top_score,
                        self.selected_mode_idx, self.start_stage, self.start_speed,
                        self.difficulty, self.args.crt, ship_idx=self.ship_idx,
                    )
            elif self.state == "SETUP":
                self._handle_setup_keys(keys)
                if self.should_exit:
                    break
                if self.state == "TITLE":
                    render_title_screen(
                        stdscr, self.pal, self.args.ascii, self.top_score,
                        self.selected_mode_idx, self.start_stage, self.start_speed,
                        self.difficulty, self.args.crt, ship_idx=self.ship_idx,
                    )
                elif self.state == "SETUP":
                    render_setup_screen(
                        stdscr, self.pal, self.args.ascii, self.active_mode,
                        self.setup_focus, self.setup_level, self.start_stage,
                        self.setup_stage_random, self.ship_idx, self.ship2_idx,
                        self.p2_ai, self.args.crt,
                    )
            else:
                self._handle_play_keys(keys)
                if self.should_exit:
                    break
                if self.state != "PLAY" or self.board is None:
                    render_title_screen(
                        stdscr, self.pal, self.args.ascii, self.top_score,
                        self.selected_mode_idx, self.start_stage, self.start_speed,
                        self.difficulty, self.args.crt, ship_idx=self.ship_idx,
                    )
                    stdscr.noutrefresh()
                    curses.doupdate()
                    continue
                assert self.board is not None
                if not self.paused:
                    if self.ai1 is not None:
                        self.ai1.step(self.board, dt)
                    if self.active_mode == "coop":
                        if self.bridge is not None:
                            cmd = self.bridge.poll_command()
                            if cmd is not None:
                                self.board.apply_bridge_command(cmd)
                        if self.p2_ai and self.ai2 is not None and (self.bridge is None or not self.bridge.connected):
                            self.ai2.step(self.board, dt, for_p2=True)
                    self.board.step(dt)
                    if self.active_mode == "coop" and self.bridge is not None and self.bridge.connected:
                        self.bridge.send_state(self.board.export_bridge_state())
                    if can_save_high_score(self.args, self.active_mode, self.demo_active):
                        if self.board.score > self.best_session_score:
                            self.best_session_score = self.board.score
                    if self.board2 is not None:
                        if self.ai2 is not None:
                            self.ai2.step(self.board2, dt)
                        self.board2.step(dt)
                        if self.board.pending_garbage_out > 0:
                            self.board2.pending_garbage_in += self.board.pending_garbage_out
                            self.board.pending_garbage_out = 0
                        if self.board2.pending_garbage_out > 0:
                            self.board.pending_garbage_in += self.board2.pending_garbage_out
                            self.board2.pending_garbage_out = 0
                        if self.round_winner is None and (self.board.game_over or self.board2.game_over):
                            if self.board.game_over and self.board2.game_over:
                                self.round_winner = "draw"
                            elif self.board2.game_over:
                                self.round_winner = "p1"
                                self.p1_wins += 1
                                self.board.game_over = True
                            else:
                                self.round_winner = "p2"
                                self.p2_wins += 1
                                self.board2.game_over = True

                if self.active_mode in ("arcade", "coop"):
                    p2_lbl = "BRIDGE" if (self.bridge is not None and self.bridge.connected) else ("AI" if self.p2_ai else "KEYS")
                    render_1p_screen(
                        stdscr, self.board, self.top_score, self.pal,
                        self.args.ascii, self.paused, self.demo_active, self.args.crt,
                        p2_mode_label=p2_lbl,
                    )
                else:
                    assert self.board2 is not None
                    render_vs_screen(
                        stdscr, self.board, self.board2, (self.active_mode == "vs_cpu"),
                        self.pal, self.args.ascii, self.paused, self.p1_wins, self.p2_wins,
                        round_winner=self.round_winner,
                    )

            stdscr.noutrefresh()
            curses.doupdate()

            elapsed = time.monotonic() - now
            sleep_for = DT - elapsed
            if sleep_for > 0.002:
                time.sleep(sleep_for)

        if self.bridge is not None:
            self.bridge.close()
        self.persist_if_allowed()


# --------------------------------------------------------------------------
# Comprehensive Self-Test Suite (200+ Checks)
# --------------------------------------------------------------------------


class _MockWindow:
    """In-memory curses window for deterministic layout and bounds verification."""

    def __init__(self, rows: int, cols: int) -> None:
        self.rows = rows
        self.cols = cols
        self.buf: List[List[str]] = [[" " for _ in range(cols)] for _ in range(rows)]
        self.errors = 0

    def getmaxyx(self) -> Tuple[int, int]:
        return (self.rows, self.cols)

    def erase(self) -> None:
        self.buf = [[" " for _ in range(self.cols)] for _ in range(self.rows)]

    def addstr(self, y: int, x: int, text: str, attr: int = 0) -> None:
        if y < 0 or y >= self.rows or x < 0 or x >= self.cols:
            self.errors += 1
            raise curses.error("out of bounds")
        if y == self.rows - 1 and x + len(text) >= self.cols:
            self.errors += 1
            raise curses.error("bottom-right corner write")
        for i, ch in enumerate(text):
            if x + i < self.cols:
                self.buf[y][x + i] = ch

    def text_lines(self) -> List[str]:
        return ["".join(r) for r in self.buf]


def run_self_test() -> int:
    passed = 0
    failed = 0

    def check(cond: bool, msg: str) -> None:
        nonlocal passed, failed
        if cond:
            passed += 1
        else:
            failed += 1
            print(f"FAIL: {msg}", file=sys.stderr)

    # 1. Spiral walk verification across multiple rectangle sizes (36 checks)
    for w in range(2, 8):
        for h in range(2, 8):
            cells = spiral_walk_cells(1, 2, 1 + w - 1, 2 + h - 1)
            check(
                len(cells) == w * h and len(set(cells)) == w * h and cells[0] == (1, 2 + h - 1),
                f"spiral_walk {w}x{h} visits all cells from bottom-left",
            )

    # 2. Rectangle completion: valid rectangles & squares (32 checks)
    rect_cases = [
        (2, 2, True), (3, 2, False), (2, 3, False), (3, 3, True),
        (4, 3, False), (4, 4, True), (5, 2, False), (5, 3, False),
    ]
    for w, h, is_sq in rect_cases:
        b = QuarthBoard(seed=42)
        b._clear_all_cells()
        for dy in range(h):
            for dx in range(w):
                if dx == w - 1 and dy == h - 1:
                    continue
                b.grid[3 + dy][4 + dx] = BlockCell(1, 2)
        anim = b.weld_shot_at(4 + w - 1, 3 + h - 1, 2)
        check(anim is not None, f"{w}x{h} rectangle completes on final shot")
        check(anim is not None and anim.width == w and anim.height == h, f"{w}x{h} dimensions exact")
        check(b.squares_cleared == (1 if is_sq else 0), f"{w}x{h} square bonus flag")
        if anim is not None:
            b._finish_clear_anim(anim)
        rem = sum(1 for y in range(b.dead_row) for x in range(b.cols) if b.grid[y][x] is not None)
        check(rem == 0, f"{w}x{h} cells erased cleanly after anim")

    # 3. Non-rectangular shapes must NOT clear prematurely (10 checks)
    non_rects = [
        ((0, 0), (1, 0), (0, 1)),
        ((0, 0), (1, 0), (2, 0), (1, 1)),
        ((0, 0), (1, 0), (2, 0), (0, 1), (2, 1)),
        ((0, 0), (1, 0), (2, 0), (3, 0)),
        ((0, 0), (0, 1), (0, 2), (0, 3)),
        ((0, 0), (1, 0), (2, 0), (0, 1), (2, 1), (0, 2), (1, 2), (2, 2)),
        ((0, 0), (1, 0), (2, 0), (0, 1), (1, 1)),
        ((0, 0), (1, 0), (1, 1), (2, 1)),
        ((1, 0), (0, 1), (1, 1), (2, 1), (1, 2)),
        ((0, 0),),
    ]
    for idx, shape in enumerate(non_rects):
        b = QuarthBoard(seed=100 + idx)
        b._clear_all_cells()
        for dx, dy in shape[:-1]:
            b.grid[4 + dy][4 + dx] = BlockCell(1, 1)
        lx, ly = shape[-1]
        anim = b.weld_shot_at(4 + lx, 4 + ly, 1)
        check(anim is None, f"non-rect #{idx} does NOT clear prematurely")

    # 4. Multi-cluster merge completion (4 checks)
    bm = QuarthBoard(seed=7)
    bm._clear_all_cells()
    bm.grid[3][4] = BlockCell(1, 1)
    bm.grid[4][4] = BlockCell(1, 1)
    bm.grid[3][6] = BlockCell(2, 4)
    bm.grid[4][6] = BlockCell(2, 4)
    check(bm.weld_shot_at(5, 3, 3) is None, "partial bridge does not clear yet")
    anim_m = bm.weld_shot_at(5, 4, 3)
    check(anim_m is not None and anim_m.width == 3 and anim_m.height == 2, "merged two clusters form 3x2 rect")
    check(bm.score > 0, "merged cluster awards score")
    if anim_m is not None:
        bm._finish_clear_anim(anim_m)
    check(bm.grid[3][4] is None and bm.grid[4][6] is None, "merged cluster clears all cells")

    # 5. Shot flight: ceiling vanish, welding beneath block, locked clearing cell ignore (4 checks)
    bs = QuarthBoard(seed=9)
    bs._clear_all_cells()
    bs.ship_x = 5
    bs.fire()
    for _ in range(30):
        bs.step(DT)
    check(len(bs.shots) == 0 and bs.grid[0][5] is None, "shot vanishes at ceiling with no block")
    bs.grid[5][5] = BlockCell(1, 2)
    bs.grid[5][6] = BlockCell(1, 2)
    bs.grid[6][6] = BlockCell(1, 2)
    bs.ship_x = 5
    bs.fire_cooldown = 0.0
    check(bs.fire(), "shot fires cleanly")
    for _ in range(25):
        bs.step(DT)
    check(bs.rects_cleared == 1, "flying shot welds beneath block and completes 2x2 rectangle")
    bs._clear_all_cells()
    bs.grid[5][5] = BlockCell(1, 2, clearing=True)
    bs.ship_x = 5
    bs.fire_cooldown = 0.0
    bs.fire()
    for _ in range(25):
        bs.step(DT)
    check(bs.grid[6][5] is None, "shot does not weld onto locked clearing cell")

    # 6. Chain multiplier, bonk 2x, fast-scroll bonus (5 checks)
    bc = QuarthBoard(seed=11)
    bc._clear_all_cells()
    for dy in range(2):
        for dx in range(2):
            if not (dx == 1 and dy == 1):
                bc.grid[2 + dy][2 + dx] = BlockCell(1, 1)
    a1 = bc.weld_shot_at(3, 3, 1)
    s1 = bc.score
    for dy in range(2):
        for dx in range(2):
            if not (dx == 1 and dy == 1):
                bc.grid[2 + dy][8 + dx] = BlockCell(2, 2)
    a2 = bc.weld_shot_at(9, 3, 2)
    s2 = bc.score - s1
    check(a1 is not None and a2 is not None, "two rapid 2x2 clears succeed")
    check(bc.chain == 2 and s2 > s1, "chain x2 awards higher points than chain x1")
    bc_bonk = QuarthBoard(seed=11, cheats={"bonk"})
    bc_bonk._clear_all_cells()
    for dy in range(2):
        for dx in range(2):
            if not (dx == 1 and dy == 1):
                bc_bonk.grid[2 + dy][2 + dx] = BlockCell(1, 1)
    bc_bonk.weld_shot_at(3, 3, 1)
    check(bc_bonk.score == s1 * 2, "--bonk doubles rectangle score")
    before_fast = bc.score
    bc._scroll_down_one_row(manual_fast=True)
    check(bc.score == before_fast + 10, "fast-scroll awards +10 bonus")
    check(bc.max_chain >= 2, "max_chain tracked")

    # 7. Special Type 2 (All-Clear) & Type 3 (Stage-End) progression (6 checks)
    bsp = QuarthBoard(seed=13)
    bsp._clear_all_cells()
    bsp.grid[14][1] = BlockCell(99, 4)
    bsp.grid[14][2] = BlockCell(99, 4)
    bsp.grid[3][5] = BlockCell(1, 3, special=2)
    bsp.grid[3][6] = BlockCell(1, 3, special=2)
    bsp.grid[4][5] = BlockCell(1, 3, special=2)
    a_t2 = bsp.weld_shot_at(6, 4, 3)
    check(a_t2 is not None and a_t2.special_triggered == 2, "Type 2 All-Clear detected")
    for _ in range(45):
        bsp.step(DT)
    check(bsp.grid[14][1] is None and bsp.grid[14][2] is None, "Type 2 sweep wipes unrelated blocks")
    check(bsp.score >= 5000, "Type 2 awards All-Clear bonus")

    bsp._clear_all_cells()
    bsp.grid[3][5] = BlockCell(2, 5, special=3)
    bsp.grid[3][6] = BlockCell(2, 5, special=3)
    bsp.grid[4][5] = BlockCell(2, 5, special=3)
    a_t3 = bsp.weld_shot_at(6, 4, 5)
    check(a_t3 is not None and a_t3.special_triggered == 3, "Type 3 Stage-End detected")
    for _ in range(80):
        bsp.step(DT)
    check(bsp.stage == 2, "Type 3 advances to Stage 2")
    check(bsp.lap == 0, "Stage advance resets lap to 0")

    # 8. Dead-line game over & --dev / --slime immunity + cheat modifiers (6 checks)
    bg = QuarthBoard(seed=15)
    bg._clear_all_cells()
    bg.grid[bg.dead_row - 1][3] = BlockCell(1, 6)
    bg._scroll_down_one_row()
    check(bg.game_over, "block crossing dead-line triggers game_over")

    bg_dev = QuarthBoard(seed=15, cheats={"dev"})
    bg_dev._clear_all_cells()
    bg_dev.grid[bg_dev.dead_row - 1][3] = BlockCell(1, 6)
    bg_dev._scroll_down_one_row()
    check(not bg_dev.game_over, "--dev prevents dead-line game_over")

    bg_slime = QuarthBoard(seed=15, cheats={"slime"})
    bg_slime._clear_all_cells()
    bg_slime.grid[bg_slime.dead_row - 1][3] = BlockCell(1, 6)
    bg_slime._scroll_down_one_row()
    check(not bg_slime.game_over and bg_slime.slime_saves == 1, "--slime auto-clears bottom row on danger")

    b_norm = QuarthBoard(seed=1)
    b_miku = QuarthBoard(seed=1, cheats={"miku"})
    b_nyaa = QuarthBoard(seed=1, cheats={"nyaa"})
    check(b_miku.current_scroll_rate() < b_nyaa.current_scroll_rate() < b_norm.current_scroll_rate(), "miku < nyaa < normal scroll rate")
    b_lyna = QuarthBoard(seed=1, cheats={"lyna"})
    check(b_lyna.fire_interval() < b_norm.fire_interval(), "--lyna faster fire rate")
    check(b_nyaa.fire_interval() < b_norm.fire_interval(), "--nyaa faster fire rate")

    # 9. Smart AI (--demo) actually completes rectangles (3 checks)
    b_ai = QuarthBoard(seed=42)
    ai = QuarthAI(move_interval=0.04, fire_interval=0.08)
    for _ in range(360):
        ai.step(b_ai, DT)
        b_ai.step(DT)
        if b_ai.rects_cleared >= 3:
            break
    check(b_ai.rects_cleared >= 3, f"AI demo completes >=3 rectangles (got {b_ai.rects_cleared})")
    check(b_ai.score >= 1200, f"AI demo earns >=1200 points (got {b_ai.score})")
    check(not b_ai.game_over, "AI demo survives initial simulation")

    # 10. VS mode garbage transfer (3 checks)
    v1 = QuarthBoard(cols=COLS_VS, seed=20, vs_mode=True)
    v2 = QuarthBoard(cols=COLS_VS, seed=21, vs_mode=True)
    v1._clear_all_cells()
    for dy in range(3):
        for dx in range(3):
            if not (dx == 2 and dy == 2):
                v1.grid[3 + dy][3 + dx] = BlockCell(1, 1)
    v1.weld_shot_at(5, 5, 1)
    check(v1.pending_garbage_out >= 1, "3x3 VS clear generates outgoing garbage")
    v2.pending_garbage_in += v1.pending_garbage_out
    v1.pending_garbage_out = 0
    v2._apply_vs_garbage()
    check(v2.pending_garbage_in == 0, "opponent consumes incoming garbage")
    check(v1.cols == COLS_VS and v2.cols == COLS_VS, "VS boards use 12 columns")

    # 11. Selectable extra-quarthy ships & --ship CLI option (18 checks)
    check(len(SHIP_CATALOG) == 6, "6 selectable extra-quarthy ship designs")
    for idx, (skey, sname, wu, cu, wa, ca, scol) in enumerate(SHIP_CATALOG):
        check(resolve_ship_index(skey) == idx, f"--ship {skey} resolves to index {idx}")
        check(resolve_ship_index(str(idx + 1)) == idx, f"--ship {idx + 1} resolves to index {idx}")
        ns_s = parse_args(["--ship", skey])
        check(resolve_ship_index(ns_s.ship) == idx and len(wu) == 5 and len(wa) == 5, f"ship {skey} 5-char sprites valid")

    # 12. Esc CSI / SS3 decoder (intact, split, mid-CSI resize, truncated, unknown, bare Esc) (29 checks)
    dec = EscKeyDecoder(esc_wait_s=0.05)
    t = 10.0
    for seq_prefix, mapping in ((ord("["), CSI_FINAL_MAP), (ord("O"), SS3_FINAL_MAP)):
        for final_ch, expected in mapping.items():
            dec.reset()
            r1 = dec.feed_code(27, t)
            r2 = dec.feed_code(seq_prefix, t + 0.005)
            r3 = dec.feed_code(ord(final_ch), t + 0.010)
            check(r1 == [] and r2 == [] and r3 == [expected], f"intact ESC {chr(seq_prefix)} {final_ch} -> {expected}")
            dec.reset()
            dec.feed_code(27, t)
            dec.feed_code(seq_prefix, t + 0.020)
            r_res = dec.feed_code(curses.KEY_RESIZE, t + 0.025)
            r_fin = dec.feed_code(ord(final_ch), t + 0.030)
            check(r_res == [] and expected in r_fin and KEY_RESIZE in r_fin, f"split+resize ESC {chr(seq_prefix)} {final_ch}")
            check(KEY_ESC not in r_fin, f"no bare ESC on {chr(seq_prefix)} {final_ch}")

    dec.reset()
    out_p: List[str] = []
    for ch in (27, ord("["), ord("1"), ord(";"), ord("2"), ord("A")):
        out_p.extend(dec.feed_code(ch, t))
    check(out_p == [KEY_UP], "parameterized CSI arrow decoded")

    dec.reset()
    out_u: List[str] = []
    for ch in (27, ord("["), ord("9"), ord("~")):
        out_u.extend(dec.feed_code(ch, t))
    check(out_u == [], "unknown CSI ignored cleanly")

    dec.reset()
    dec.feed_code(27, t)
    dec.feed_code(ord("["), t + 0.01)
    check(dec.poll_timeout(t + 0.06) == [], "truncated CSI discarded on timeout (no bare ESC)")

    dec.reset()
    dec.feed_code(27, t)
    check(dec.poll_timeout(t + 0.03) == [], "bare ESC waits full 50ms")
    check(dec.poll_timeout(t + 0.06) == [KEY_ESC], "bare ESC emitted after 50ms")

    # 13. CLI --help hides all 7 cheat flags & documents --ship, plus save guards (20 checks)
    help_proc = subprocess.run(
        [sys.executable, "-B", os.path.abspath(__file__), "--help"],
        capture_output=True, text=True, timeout=10,
    )
    check(help_proc.returncode == 0, "--help exits 0")
    check("--ship" in help_proc.stdout, "--ship is documented in --help")
    for flag in HIDDEN_CHEAT_FLAGS:
        check(f"--{flag}" not in help_proc.stdout, f"--{flag} hidden from --help")
        ns = parse_args([f"--{flag}"])
        check(not can_save_high_score(ns, "arcade", False), f"--{flag} blocks high-score saving")
    check(not can_save_high_score(parse_args(["--demo"]), "arcade", True), "--demo blocks saving")
    check(not can_save_high_score(parse_args(["--self-test"]), "arcade", False), "--self-test blocks saving")
    check(not can_save_high_score(parse_args(["--mode", "vs_2p"]), "vs_2p", False), "vs_2p blocks saving")
    check(can_save_high_score(parse_args([]), "arcade", False), "normal 1P arcade allows saving")

    # 14. Persistence resilience (12 checks)
    tmp_root = tempfile.mkdtemp(prefix="tty_quarth_test_")
    try:
        p_ok = os.path.join(tmp_root, "ok", "top_score.json")
        check(save_top_score(1234, p_ok), "atomic save succeeds")
        check(load_top_score(p_ok) == 1234, "load_top_score reads 1234")
        check(save_top_score(500, p_ok) and load_top_score(p_ok) == 1234, "save never downgrades top_score")
        check(save_top_score(5678, p_ok) and load_top_score(p_ok) == 5678, "save upgrades top_score")

        p_dir = os.path.join(tmp_root, "dir_path")
        os.makedirs(p_dir, exist_ok=True)
        check(not save_top_score(999, p_dir), "directory at save path handled without crashing")

        p_sym = os.path.join(tmp_root, "dangling.json")
        os.symlink(os.path.join(tmp_root, "nonexistent_target.json"), p_sym)
        check(not save_top_score(999, p_sym), "dangling symlink handled without crashing")
        check(load_top_score(p_sym) == 0, "load from dangling symlink returns 0")

        ro_dir = os.path.join(tmp_root, "ro_dir")
        os.makedirs(ro_dir, exist_ok=True)
        os.chmod(ro_dir, 0o555)
        try:
            res_ro = save_top_score(999, os.path.join(ro_dir, "top_score.json"))
            check(isinstance(res_ro, bool), "read-only dir does not crash")
        finally:
            os.chmod(ro_dir, 0o755)

        ro_file = os.path.join(tmp_root, "ro_file.json")
        save_top_score(100, ro_file)
        os.chmod(ro_file, 0o444)
        try:
            res_rof = save_top_score(200, ro_file)
            check(isinstance(res_rof, bool), "read-only file does not crash")
        finally:
            os.chmod(ro_file, 0o644)

        p_bad = os.path.join(tmp_root, "bad.json")
        with open(p_bad, "w", encoding="utf-8") as f:
            f.write("{not valid json")
        check(load_top_score(p_bad) == 0, "corrupt JSON loads as 0")
        check(save_top_score(420, p_bad) and load_top_score(p_bad) == 420, "save recovers from corrupt JSON")
        check(clamp_top(-5) == 0 and clamp_top(999_999_999) == MAX_TOP_SCORE, "clamp_top bounds enforced")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)

    # 15. Layout safety across sizes (80x24, 100x30, 64x20, 58x18, 20x3, 10x5, 1x1) (42 checks)
    pal = Palette(crt=False, no_color=True)
    b_lay = QuarthBoard(seed=99, ship_idx=1)
    b_vs1 = QuarthBoard(cols=COLS_VS, seed=99, vs_mode=True, ship_idx=0)
    b_vs2 = QuarthBoard(cols=COLS_VS, seed=100, vs_mode=True, ship_idx=2)
    sizes = ((80, 24), (100, 30), (64, 20), (58, 18), (20, 3), (10, 5), (1, 1))
    for cols, rows in sizes:
        for ascii_m in (False, True):
            mw = _MockWindow(rows, cols)
            render_title_screen(mw, pal, ascii_m, 12345, 0, 1, 0, "normal", False, ship_idx=2)
            check(mw.errors == 0, f"title layout {cols}x{rows} ascii={ascii_m} zero errors")
            mw2 = _MockWindow(rows, cols)
            render_1p_screen(mw2, b_lay, 12345, pal, ascii_m, False, False, False)
            check(mw2.errors == 0, f"1P layout {cols}x{rows} ascii={ascii_m} zero errors")
            mw3 = _MockWindow(rows, cols)
            render_vs_screen(mw3, b_vs1, b_vs2, True, pal, ascii_m, False, 1, 0)
            check(mw3.errors == 0, f"VS layout {cols}x{rows} ascii={ascii_m} zero errors")

    # Verify all 6 ship sprites render cleanly at left/right playfield edges at 80x24 (12 checks)
    for s_idx in range(len(SHIP_CATALOG)):
        for edge_x in (0, COLS_1P - 1):
            b_edge = QuarthBoard(seed=5, ship_idx=s_idx)
            b_edge.ship_x = edge_x
            mw_e = _MockWindow(24, 80)
            render_1p_screen(mw_e, b_edge, 0, pal, False, False, False, False)
            check(mw_e.errors == 0, f"ship {s_idx} at edge col {edge_x} renders with zero errors")

    # Verify title splash credits, ship selector, & NO copyright line at 80x24 (6 checks)
    mw80 = _MockWindow(24, 80)
    render_title_screen(mw80, pal, False, 9900, 0, 1, 0, "normal", False, ship_idx=0)
    title_blob = "\n".join(mw80.text_lines())
    check("Q U A R T H" in title_blob, "title has bold Q U A R T H marquee")
    check("PRODUCED BY GROK" in title_blob, "title has PRODUCED BY GROK")
    check("PRESENTED BY ODGERZ" in title_blob, "title has PRESENTED BY ODGERZ")
    check("COPYRIGHT" not in title_blob.upper() and "©" not in title_blob, "title has NO copyright line")
    check("Q:Quit" in title_blob, "80x24 title key bar unclipped")
    mw80_su = _MockWindow(24, 80)
    render_setup_screen(mw80_su, pal, False, "arcade", 2, 1, 1, False, 0, 2, False, False)
    check("VIC VIPER" in "\n".join(mw80_su.text_lines()), "80x24 Screen 2 setup shows ship selector")

    mw1p = _MockWindow(24, 80)
    render_1p_screen(mw1p, b_lay, 9900, pal, False, False, False, False)
    blob1p = "\n".join(mw1p.text_lines())
    check("Q:Quit" in blob1p and "P:Pause" in blob1p, "80x24 1P key bar unclipped")
    check("STAGE 01" in blob1p and "SCORE" in blob1p, "80x24 1P HUD complete")

    # 16. Live PTY signal exit & save-guard tests (SIGINT, SIGTERM, --demo, all 7 hidden cheats) (12 checks)
    pty_root = tempfile.mkdtemp(prefix="tty_quarth_pty_")
    try:
        def run_in_pty(extra_args: List[str], home_dir: str, send_bytes: bytes, sig: Optional[int] = None) -> int:
            master_fd, slave_fd = pty.openpty()
            fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 80, 0, 0))
            env = os.environ.copy()
            env["HOME"] = home_dir
            env["XDG_DATA_HOME"] = os.path.join(home_dir, ".local", "share")
            env["TERM"] = "xterm-256color"
            proc = subprocess.Popen(
                [sys.executable, "-B", os.path.abspath(__file__), *extra_args],
                stdin=slave_fd, stdout=slave_fd, stderr=slave_fd,
                env=env, close_fds=True,
            )
            os.close(slave_fd)
            try:
                time.sleep(0.22)
                if send_bytes:
                    if send_bytes.startswith(b"\r\r") and len(send_bytes) > 2:
                        os.write(master_fd, b"\r")
                        time.sleep(0.12)
                        os.write(master_fd, b"\r")
                        time.sleep(0.12)
                        for b_ch in send_bytes[2:]:
                            os.write(master_fd, bytes([b_ch]))
                            time.sleep(0.015)
                    elif send_bytes.startswith(b"\r") and len(send_bytes) > 1:
                        os.write(master_fd, b"\r")
                        time.sleep(0.12)
                        for b_ch in send_bytes[1:]:
                            os.write(master_fd, bytes([b_ch]))
                            time.sleep(0.015)
                    else:
                        os.write(master_fd, send_bytes)
                time.sleep(0.25)
                if sig is not None:
                    proc.send_signal(sig)
                rc = proc.wait(timeout=5)
                return rc
            finally:
                try:
                    os.close(master_fd)
                except OSError:
                    pass
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=2)

        for sig_name, sig_num in (("SIGINT", signal.SIGINT), ("SIGTERM", signal.SIGTERM)):
            hdir = os.path.join(pty_root, f"sig_{sig_name}")
            os.makedirs(hdir, exist_ok=True)
            rc = run_in_pty(["--seed", "42"], hdir, b"\r\r" + b"s" * 20, sig=sig_num)
            sp = os.path.join(hdir, ".local", "share", "tty-quarth", "top_score.json")
            check(rc == 0, f"live PTY {sig_name} exits cleanly with rc=0 (got {rc})")
            check(os.path.exists(sp) and load_top_score(sp) > 0, f"live PTY {sig_name} persists top_score.json")

        hdemo = os.path.join(pty_root, "demo_guard")
        os.makedirs(hdemo, exist_ok=True)
        rc_d = run_in_pty(["--demo", "--seed", "42"], hdemo, b"", sig=signal.SIGTERM)
        sp_d = os.path.join(hdemo, ".local", "share", "tty-quarth", "top_score.json")
        check(rc_d == 0 and not os.path.exists(sp_d), "live PTY --demo exits 0 and never creates top_score.json")

        for flag in HIDDEN_CHEAT_FLAGS:
            hf = os.path.join(pty_root, f"cheat_{flag}")
            os.makedirs(hf, exist_ok=True)
            sp_f = os.path.join(hf, ".local", "share", "tty-quarth", "top_score.json")
            save_top_score(50, sp_f)
            rc_f = run_in_pty([f"--{flag}", "--seed", "42"], hf, b"\r\r" + b"s" * 18, sig=signal.SIGTERM)
            check(
                rc_f == 0 and load_top_score(sp_f) == 50,
                f"live PTY --{flag} exits 0 and never modifies top_score.json",
            )
    finally:
        shutil.rmtree(pty_root, ignore_errors=True)

    # 17. QA regression suite: formations, L/U/T/step partial fills, anti-tunneling, VS garbage & winner,
    #     title-demo save guard, bool top_score, CLI range validation, wall ship alignment, resize scaling
    all_shapes = (
        [("T1", i, s) for i, s in enumerate(FORMATIONS_TIER1)]
        + [("T2", i, s) for i, s in enumerate(FORMATIONS_TIER2)]
        + [("T3", i, s) for i, s in enumerate(FORMATIONS_TIER3)]
        + [("SPEC2", 0, SPECIAL_ALL_CLEAR_SHAPE), ("SPEC3", 0, SPECIAL_STAGE_END_SHAPE), ("VS_G", 0, VS_GARBAGE_SHAPE)]
    )
    for tier, idx, shp in all_shapes:
        ok_f, reason_f = validate_formation(shp)
        check(ok_f, f"formation {tier}[{idx}] valid (4-connected & zero upward cavities): {reason_f}")

    # L/U/T/step partial-fill regression tests: must NOT clear on 1st/2nd partial shots, MUST clear on final shot
    partial_cases = [
        ("2x3 L", ((0, 0), (1, 0), (0, 1), (0, 2)), [(1, 1)], (1, 2), 2, 3),
        ("3x2 L", ((0, 0), (1, 0), (2, 0), (0, 1)), [(1, 1)], (2, 1), 3, 2),
        ("3x3 U", ((0, 0), (1, 0), (2, 0), (0, 1), (2, 1), (0, 2), (2, 2)), [(1, 1)], (1, 2), 3, 3),
        ("3x2 T", ((0, 0), (1, 0), (2, 0), (1, 1)), [(0, 1)], (2, 1), 3, 2),
        ("3x3 step", ((0, 0), (1, 0), (2, 0), (0, 1), (1, 1), (0, 2)), [(2, 1), (1, 2)], (2, 2), 3, 3),
    ]
    for cname, base_shape, partial_shots, final_shot, ew, eh in partial_cases:
        bp = QuarthBoard(seed=501)
        bp._clear_all_cells()
        for dx, dy in base_shape:
            bp.grid[4 + dy][4 + dx] = BlockCell(1, 2)
        for sx, sy in partial_shots:
            res_p = bp.weld_shot_at(4 + sx, 4 + sy, 2)
            check(res_p is None, f"{cname} does NOT clear prematurely on partial shot ({sx},{sy})")
        fx, fy = final_shot
        res_f = bp.weld_shot_at(4 + fx, 4 + fy, 2)
        check(
            res_f is not None and res_f.width == ew and res_f.height == eh,
            f"{cname} clears cleanly as {ew}x{eh} on final missing cell ({fx},{fy})",
        )

    # Anti-tunneling during scroll: block scrolled onto shot's current row welds underneath instead of tunneling
    bt = QuarthBoard(seed=601)
    bt._clear_all_cells()
    bt.grid[8][5] = BlockCell(1, 3)
    bt.shots.append(Shot(x=5, y=8.2, color_idx=3))
    bt._update_shots(DT)
    check(bt.grid[9][5] is not None and bt.grid[9][5].is_shot, "shot welds beneath block when scroll overlaps shot row")

    # VS garbage accounting: 5 pending places at most 3 and leaves exact remainder (never drops units)
    vg = QuarthBoard(cols=COLS_VS, seed=701, vs_mode=True)
    vg._clear_all_cells()
    vg.pending_garbage_in = 5
    vg._apply_vs_garbage()
    placed_cells = sum(1 for y in range(vg.dead_row) for x in range(vg.cols) if vg.grid[y][x] is not None)
    check(
        placed_cells == (5 - vg.pending_garbage_in) * 3 and vg.pending_garbage_in == 2,
        f"VS garbage places exact units without dropping (cells={placed_cells}, rem={vg.pending_garbage_in})",
    )

    # VS explicit round_winner banner (P1 win, P2/CPU win, Draw) + 64x20 compact panel non-clipping
    vb1 = QuarthBoard(cols=COLS_VS, seed=801, vs_mode=True)
    vb2 = QuarthBoard(cols=COLS_VS, seed=802, vs_mode=True)
    vb1.game_over = True
    vb2.game_over = True
    for rw, vs_c, expected_txt in (("p1", True, "P1 WINS!"), ("p2", True, "CPU WINS!"), ("p2", False, "P2 WINS!"), ("draw", True, "DRAW!")):
        mw_v = _MockWindow(24, 80)
        render_vs_screen(mw_v, vb1, vb2, vs_c, pal, False, False, 1, 0, round_winner=rw)
        vblob = "\n".join(mw_v.text_lines())
        check(expected_txt in vblob, f"VS banner shows {expected_txt} for round_winner={rw}")
    mw_v64 = _MockWindow(20, 64)
    render_vs_screen(mw_v64, vb1, vb2, True, pal, False, False, 1, 0, round_winner="p1")
    check(mw_v64.errors == 0 and "P1 WINS!" in "\n".join(mw_v64.text_lines()), "VS 64x20 renders compact panel cleanly")

    # Title-screen Demo (D) -> Esc -> Q must NEVER save AI score to top_score.json
    app_demo = QuarthApp(parse_args(["--seed", "42"]))
    app_demo._handle_title_keys(["d"])
    check(app_demo.demo_active and app_demo.board is not None, "title 'D' launches demo")
    assert app_demo.board is not None
    app_demo.board.score = 9999
    app_demo._handle_play_keys([KEY_ESC])
    check(app_demo.state == "TITLE" and app_demo.current_saveable_score() == 0, "Esc from title-demo clears demo score (cannot save)")

    # clamp_top rejects JSON booleans
    check(clamp_top(True) == 0 and clamp_top(False) == 0, "clamp_top rejects bool True/False")

    # CLI range validation rejects out-of-range --level and --speed
    for bad_argv in (["--level", "0"], ["--level", "11"], ["--speed", "-1"], ["--speed", "10"]):
        raised = False
        try:
            # Suppress argparse stderr output during test
            old_err = sys.stderr
            sys.stderr = open(os.devnull, "w")
            try:
                parse_args(bad_argv)
            finally:
                sys.stderr.close()
                sys.stderr = old_err
        except SystemExit as se:
            raised = (se.code == 2)
        check(raised, f"CLI rejects invalid args {bad_argv}")

    # Dynamic resize scaling: 160x45 expands cell_w and cell_h > 1; 80x24 stays 3x1
    cw80, ch80, vr80, _ = compute_1p_layout(24, 80)
    cw160, ch160, vr160, _ = compute_1p_layout(45, 160)
    check((cw80, ch80, vr80) == (3, 1, 21), f"80x24 stays 3x1 (got {cw80}x{ch80} vis={vr80})")
    check(cw160 >= 5 and ch160 == 2 and vr160 == 21, f"160x45 scales up to >=5x2 (got {cw160}x{ch160})")
    mw160 = _MockWindow(45, 160)
    render_1p_screen(mw160, b_lay, 12345, pal, False, True, False, False)
    check(mw160.errors == 0 and "PAUSED" in "\n".join(mw160.text_lines()), "160x45 scaled 1P + PAUSED renders cleanly")

    # Edge ship cannon alignment: muzzle sits at exact aim column at col 0 and col COLS_1P-1
    for edge_col in (0, COLS_1P - 1):
        b_al = QuarthBoard(seed=5, ship_idx=0)
        b_al.ship_x = edge_col
        mw_al = _MockWindow(24, 80)
        render_1p_screen(mw_al, b_al, 0, pal, False, False, False, False)
        ship_line = mw_al.text_lines()[21]  # oy=0, border=1, dead_row=20 -> line 21
        expected_x = 1 + edge_col * 3 + 1
        check(ship_line[expected_x] == "▲", f"ship cannon ▲ aligns at col {edge_col} (x={expected_x}, got {ship_line[expected_x]!r})")

    # Chain timer tightened to 1.8s
    check(bc.chain_timer <= 1.8 + 1e-6, f"chain_timer tightened to <=1.8s (got {bc.chain_timer})")

    # MSX2-style beveled tiles: every Unicode cell is countable, zero black gaps
    for cw, want_n, want_s in ((1, "█", "▓"), (2, "█▓", "▒▓"), (3, "▓█▓", "▒▓▒"), (5, "▓███▓", "▒▓▓▓▒"), (6, "▓████▓", "▒▓▓▓▓▒")):
        g_n, b_n, r_n = _cell_glyph(BlockCell(1, 1, is_shot=False), cw, False, None, 0.0)
        check(g_n == want_n and len(g_n) == cw and not b_n and not r_n, f"normal block bevel at cell_w={cw} is {want_n!r} (got {g_n!r})")
        g_s, b_s, r_s = _cell_glyph(BlockCell(1, 1, is_shot=True), cw, False, None, 0.0)
        check(g_s == want_s and len(g_s) == cw and b_s and not r_s, f"welded shot bevel at cell_w={cw} is {want_s!r} (got {g_s!r})")
        check(" " not in g_n and " " not in g_s, f"beveled tiles at cell_w={cw} have zero black gaps")
        g_na, _, _ = _cell_glyph(BlockCell(1, 1, is_shot=False), cw, True, None, 0.0)
        g_sa, _, _ = _cell_glyph(BlockCell(1, 1, is_shot=True), cw, True, None, 0.0)
        check(g_na == "=" * cw and g_sa == "#" * cw, f"--ascii glyphs unchanged at cell_w={cw}")
    g_shot, b_shot, r_shot = _cell_glyph(BlockCell(1, 1, is_shot=True), 3, False, None, 0.0)
    check(g_shot == "▒▓▒" and b_shot and not r_shot, f"welded shot glyph is beveled flush ▒▓▒ (got {g_shot!r})")
    g_star, b_star, r_star = _cell_glyph(BlockCell(1, 3, special=2), 3, False, None, 0.0)
    check(g_star == " ★ " and b_star and r_star, f"star glyph is solid reverse-video ' ★ ' (got {g_star!r})")

    # ------------------------------------------------------------------
    # Pre-v1.0.0 Feature Suite: Title Overhaul, Screen 2 Setup, Dense Walls, 2P Co-op & Bridge
    # ------------------------------------------------------------------

    mw_t = _MockWindow(24, 80)
    render_title_screen(mw_t, pal, False, 148500, 0)
    t_blob = "\n".join(mw_t.text_lines())
    check("Q U A R T H" in t_blob, "Title screen shows bold Q U A R T H marquee")
    check("PRODUCED BY GROK" in t_blob and "PRESENTED BY ODGERZ" in t_blob, "Title screen shows credit line")
    check("COPYRIGHT" not in t_blob.upper() and "(C)" not in t_blob.upper(), "Title screen has NO copyright line")
    for m_lbl in ("1 PLAYER", "2P CO-OP", "1P VS CPU", "2P VS PLAY", "DEMO"):
        check(m_lbl in t_blob, f"Title PLAY SELECT lists {m_lbl}")
    check("SHIP [" not in t_blob, "Screen 1 title has no ship-select clutter")

    app_su = QuarthApp(parse_args(["--seed", "101"]))
    check(app_su.state == "TITLE", "App starts on Screen 1 TITLE")
    app_su._handle_title_keys([KEY_DOWN])
    check(app_su.mode_list[app_su.selected_mode_idx] == "coop", "Title DOWN selects 2P CO-OP")
    app_su._handle_title_keys([KEY_ENTER])
    check(app_su.state == "SETUP" and app_su.active_mode == "coop", "Title ENTER enters Screen 2 SETUP for coop")
    app_su._handle_setup_keys([KEY_DOWN])
    check(app_su.setup_level == 2, "Setup DOWN advances Level 1 -> 2")
    app_su._handle_setup_keys([KEY_TAB])
    check(app_su.setup_focus == 1, "Setup TAB switches focus to STAGE")
    app_su._handle_setup_keys([KEY_UP])
    check(app_su.setup_stage_random, "Setup UP from stage 1 selects RANDOM")
    app_su._handle_setup_keys([KEY_DOWN, KEY_RIGHT])
    check((not app_su.setup_stage_random) and app_su.start_stage == 2, "Setup grid navigates to Stage 2")
    app_su._handle_setup_keys([KEY_TAB, KEY_RIGHT, "c", "b"])
    check(app_su.setup_focus == 2 and app_su.ship_idx == 1 and app_su.p2_ai, "Setup SHIP tray selects P1/P2 ships & toggles P2 AI")
    app_su._handle_setup_keys([KEY_ESC])
    check(app_su.state == "TITLE", "Setup ESC returns cleanly to TITLE")
    app_su._handle_title_keys([KEY_ENTER])
    app_su._handle_setup_keys([KEY_ENTER])
    check(app_su.state == "PLAY" and app_su.board is not None and app_su.board.coop_mode, "Setup ENTER launches 2P CO-OP")

    for (sh, sw) in ((20, 64), (24, 80), (36, 120)):
        for asc_m in (False, True):
            mw_su = _MockWindow(sh, sw)
            render_setup_screen(mw_su, pal, asc_m, "coop", 2, 2, 3, False, 0, 2, True, False)
            su_blob = "\n".join(mw_su.text_lines())
            check(mw_su.errors == 0 and "LEVEL" in su_blob and "STAGE" in su_blob and "SHIP SELECT" in su_blob,
                  f"Setup screen renders cleanly at {sw}x{sh} ascii={asc_m}")

    b_dense = QuarthBoard(cols=COLS_1P, stage=2, level_tier=2, seed=202)
    init_fids = {
        b_dense.grid[y][x].formation_id
        for y in range(b_dense.dead_row)
        for x in range(b_dense.cols)
        if b_dense.grid[y][x] is not None
    }
    check(len(init_fids) >= 4, f"Dense initial board spawns >=4 formations (got {len(init_fids)})")
    b_dense._clear_all_cells()
    b_dense._spawn_formation_at_top()
    wave_fids = {
        b_dense.grid[y][x].formation_id
        for y in range(b_dense.dead_row)
        for x in range(b_dense.cols)
        if b_dense.grid[y][x] is not None
    }
    check(len(wave_fids) >= 2, f"Dense top wave packs >=2 side-by-side formations (got {len(wave_fids)})")

    b_co = QuarthBoard(cols=COLS_1P, stage=1, seed=303, coop_mode=True, ship_idx=0, ship2_idx=2)
    b_co._clear_all_cells()
    p1x0, p2x0 = b_co.ship_x, b_co.ship2_x
    b_co.move_ship(-1)
    b_co.move_ship2(1)
    check(b_co.ship_x == p1x0 - 1 and b_co.ship2_x == p2x0 + 1, "Co-op P1 and P2 ships move independently")
    check(b_co.fire() and b_co.fire2(), "Co-op P1 and P2 fire simultaneously")
    check(any(s.owner == 1 for s in b_co.shots) and any(s.owner == 2 for s in b_co.shots), "Co-op shots track owner 1 & 2")
    b_co.shots.clear()
    for dx, dy in ((0, 0), (1, 0), (0, 1)):
        b_co.grid[5 + dy][2 + dx] = BlockCell(10, 1)
        b_co.grid[5 + dy][10 + dx] = BlockCell(11, 5)
    res_p1 = b_co.weld_shot_at(3, 6, 1, owner=1)
    res_p2 = b_co.weld_shot_at(11, 6, 5, owner=2)
    check(res_p1 is not None and res_p2 is not None, "Co-op P1 and P2 each complete rectangles")
    check(b_co.score_p1 > 0 and b_co.score_p2 > 0 and b_co.score == b_co.score_p1 + b_co.score_p2,
          f"Co-op credits separate P1/P2 scores (p1={b_co.score_p1}, p2={b_co.score_p2}, team={b_co.score})")
    ai_w = QuarthAI(move_interval=0.0, fire_interval=0.0)
    b_co2 = QuarthBoard(cols=COLS_1P, stage=1, seed=304, coop_mode=True)
    for _ in range(15):
        ai_w.step(b_co2, DT, for_p2=True)
        b_co2.step(DT)
    check(not b_co2.game_over, "Co-op P2 AI wingman runs cleanly without errors")
    mw_co = _MockWindow(24, 80)
    render_1p_screen(mw_co, b_co, 0, pal, False, False, False, False, p2_mode_label="AI")
    co_blob = "\n".join(mw_co.text_lines())
    check(mw_co.errors == 0 and "2P CO-OP" in co_blob and "TEAM" in co_blob, "2P Co-op screen renders cleanly at 80x24")

    for argv_g, mode_g in (
        (["--mode", "coop"], "coop"),
        (["--2p"], "coop"),
        (["--2P"], "coop"),
        (["--coop"], "coop"),
        (["--p2-ai"], "coop"),
        (["--2p-bridge", "127.0.0.1:0"], "coop"),
    ):
        check(not can_save_high_score(parse_args(argv_g), mode_g, False), f"Save guard blocks {argv_g}")

    br = CoOpBridge("127.0.0.1:0")
    try:
        addr = br.bound_address()
        check(addr is not None, "--2p-bridge binds ephemeral TCP port")
        if isinstance(addr, tuple):
            cli = socket.create_connection((addr[0], addr[1]), timeout=1.0)
            cli.settimeout(1.0)
            try:
                b_br = QuarthBoard(cols=COLS_1P, stage=1, seed=305, coop_mode=True)
                p2_before = b_br.ship2_x
                cli.sendall(b'{"action":"right"}\n{"action":"fire"}\n')
                time.sleep(0.02)
                for _ in range(3):
                    cmd = br.poll_command()
                    if cmd is not None:
                        b_br.apply_bridge_command(cmd)
                br.send_state(b_br.export_bridge_state())
                raw_state = cli.recv(4096).decode("utf-8", "replace").strip()
                parsed_state = json.loads(raw_state.splitlines()[0]) if raw_state else {}
                check(b_br.ship2_x >= p2_before, "--2p-bridge processes P2 command")
                check(parsed_state.get("mode") == "coop" and "grid" in parsed_state, "--2p-bridge streams valid JSONL state")
            finally:
                cli.close()
    finally:
        br.close()

    print(f"tty-quarth self-test: {passed}/{passed + failed} passed")
    return 0 if failed == 0 else 1


# --------------------------------------------------------------------------
# Entry Point & Signal Handling
# --------------------------------------------------------------------------


def main(argv: Optional[Sequence[str]] = None) -> int:
    locale.setlocale(locale.LC_ALL, "")
    args = parse_args(argv)
    if args.self_test:
        return run_self_test()

    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        sys.stderr.write("tty-quarth requires an interactive terminal (TTY) on stdin and stdout.\n")
        return 1

    app = QuarthApp(args)

    def _handle_signal(signum: int, _frame: object) -> None:
        app.should_exit = True

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGQUIT, signal.SIGHUP):
        try:
            signal.signal(sig, _handle_signal)
        except (ValueError, OSError):
            pass

    os.environ.setdefault("ESCDELAY", "25")

    try:
        curses.wrapper(app.run)
    except KeyboardInterrupt:
        app.persist_if_allowed()
    except curses.error:
        app.persist_if_allowed()
    finally:
        app.persist_if_allowed()

    return 0


if __name__ == "__main__":
    sys.exit(main())
