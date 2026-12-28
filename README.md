# TTY-QUARTH

Terminal puzzle-shooter inspired by Konami's 1990 arcade / MSX2 classic *Quarth* (*Block Hole*). Zero-dependency Python 3 + curses, with 1P Arcade across 10 sectors, shared-board 2P Co-op, 1P VS CPU, 2P Local VS, 6 selectable ships, dynamic terminal-resize scaling, and a `--crt` green phosphor mode.

## Quick start

```bash
curl -fsSL https://github.com/odgerz/tty-quarth/releases/latest/download/tty-quarth.py -o tty-quarth.py && chmod +x tty-quarth.py && ./tty-quarth.py
```

Or run it with Python directly:

```bash
python3 tty-quarth.py
python3 tty-quarth.py --crt
python3 tty-quarth.py --2p --p2-ai
python3 tty-quarth.py --demo
```

Needs Python 3 and a terminal of at least 64x20. 80x24 is the native layout. No pip packages.

## Features

- **Two-screen start**: a gold & cyan `クォース` title splash with the PLAY SELECT menu (`1 PLAYER`, `2P CO-OP`, `1P VS CPU`, `2P VS PLAY`, `DEMO`), then a Game Boy-style GAME SETUP screen for Level, Stage, and ship
- **1P Arcade**: 10 sectors, `SECTOR 01: NEON DOCK` through `SECTOR 10: BLOCK HOLE`, then an endless loop. Formations scroll down toward your ship; fire block shots upward and they weld onto the lowest block in their column
- Close any rectangle or square to clear it. Squares pay a bonus, and clears in quick succession build a chain
- **Lap 4 All-Clear Star**: close the glowing `★` block to wipe the board. **Lap 8 Stage Core**: close the `◆` core to clear the stage
- Dense arcade walls pack 2-3 formations side by side, with Level `1 NORMAL`, `2 FAST`, and `3 HYPER`
- Beveled `▓█▓` block tiles and `▒▓▒` welded shots, so every cell is easy to count and welded shots stay distinct
- **2P Co-op (shared board)** (`--mode coop` / `--2p`): two ships on one 16-column board with separate `1P` / `2P` scores and a combined `TEAM` score, local 2P keys, a toggleable AI wingman (`--p2-ai` or `B`), and an optional zero-dependency JSONL bot bridge (`--2p-bridge`) over local TCP `host:port` or a Unix socket
- **1P VS CPU** and **2P Local VS**: twin 12-column boards where completed rectangles send garbage blocks to the other side
- **6 selectable ships**: VIC VIPER, TWIN CRUISER, UFO SAUCER, MECH CRAB, SIEGE TURRET, STAR WING
- **Dynamic resize scaling**: the playfield cells and HUD scale up when you maximize the terminal, and redraw cleanly when you shrink it back
- `--crt` / `--phosphor` monochrome green mode, `--ascii` glyphs, `--no-color`, and `--demo` AI attract mode
- Built-in `--self-test` suite (382/382 checks)
- Persistent 1P top score, written atomically to `~/.local/share/tty-quarth/top_score.json` (honors `XDG_DATA_HOME`). Demo, co-op, VS, and self-test runs never overwrite it
- Zero dependencies: Python 3 standard library + `curses`

## Screenshots

![Title Screen](screenshots/title.png)

*Title Screen*

![Game Setup (Level / Stage / 6 Ships)](screenshots/setup.png)

*Game Setup (Level / Stage / 6 Ships)*

![1P Arcade](screenshots/gameplay.png)

*1P Arcade*

![2P Co-op (Shared Board)](screenshots/coop.png)

*2P Co-op (Shared Board)*

![CRT Green Phosphor](screenshots/crt.png)

*CRT Green Phosphor*

## Controls

### Title & Setup

| Key | Action |
| --- | --- |
| `Up` / `Down` | Pick a mode on the title screen |
| `Enter` / `Space` | Open Game Setup; on Game Setup, launch |
| `D` | Start the demo from the title |
| `Tab` | Cycle Level / Stage / Ship on Game Setup |
| Arrows | Change the focused Level, Stage, or ship |
| `C` | Cycle ship (P2 ship in 2P modes) |
| `B` | Toggle the P2 AI wingman (2P Co-op setup) |
| `Esc` | Back to the title from Game Setup |
| `Q` | Quit |

### 1P Arcade / 1P VS CPU

| Key | Action |
| --- | --- |
| `Left` / `Right` or `A` / `D` | Move ship |
| `Space` / `Z` / `Up` / `W` | Fire block shot (tap or hold) |
| `Down` / `S` | Fast-scroll the blocks down |
| `P` | Pause |
| `Esc` | Return to the title |
| `Q` | Quit (while paused or after game over) |

### 2P Co-op & 2P Local VS

| Key | Player 1 | Player 2 |
| --- | --- | --- |
| Move | `A` / `D` | `Left` / `Right` |
| Fire | `W` / `Space` | `Up` / `Enter` |
| Fast-scroll | `S` | `Down` |

In 2P Co-op, `B` toggles the P2 AI wingman.

After a game over, `R` / `Enter` / `Space` starts again.

## Co-pilot Bridge (`--2p-bridge`)

Pass `--2p-bridge 127.0.0.1:8799` (TCP) or `--2p-bridge /tmp/quarth-coop.sock` (Unix socket) to let an external bot pilot P2 in 2P Co-op over newline-delimited JSON:

- **Game -> Bot:** `{"mode": "coop", "stage": 1, "lap": 0, "score_p1": 0, "score_p2": 0, "team_score": 0, "cols": 16, "p1_x": 4, "p2_x": 11, "game_over": false, "grid": [...], "shots": [...]}`
- **Bot -> Game:** `{"action": "left"}`, `{"action": "right"}`, `{"action": "fire"}`, `{"action": "pull"}`, or `{"dx": -1, "fire": true}`

If no bot is connected or the connection drops, P2 falls back cleanly to keyboard or `--p2-ai` control.

## CLI flags

| Flag | Effect |
| --- | --- |
| `--mode {arcade,coop,vs_cpu,vs_2p}` | Jump straight to a game mode |
| `--2p` / `--2P` / `--coop` | 2P Co-op shared-board mode |
| `--p2-ai` | AI wingman for P2 in 2P Co-op (toggle with `B`) |
| `--2p-bridge TARGET` | JSONL bot bridge for P2 (`host:port` or Unix socket) |
| `--ship SHIP` | Ship by name or `1`..`6` (`viper`, `cruiser`, `saucer`, `crab`, `turret`, `starwing`) |
| `--level LEVEL` | Starting stage `1`..`10` |
| `--speed SPEED` | Starting speed `0`..`9` |
| `--difficulty {easy,normal,hard}` | Difficulty preset (default: normal) |
| `--crt` / `--phosphor` | Monochrome green phosphor CRT styling |
| `--ascii` | ASCII-only glyphs instead of Unicode |
| `--no-color` | Disable colors (also honors `NO_COLOR`) |
| `--demo` | AI attract mode (score never saved) |
| `--seed SEED` | Random seed |
| `--self-test` | Run built-in tests and exit |
| `--version` | Print the version and exit |

## License

MIT
