# Chess Analyzer (Stockfish)

A chess analysis assistant for a school project. You enter the moves played on a real board
(yours and your opponent's), and it tells you what to play next, based on a style you choose.

## Setup (Windows)

1. Install **Python 3.10+** from python.org. During setup, tick **"Add Python to PATH"**.
   (Tkinter, which comes with it, is only used for the Browse… file picker.)
2. Download **Stockfish** from https://stockfishchess.org/download/ (Windows, "AVX2" build,
   which suits an Intel i5 12th gen). Unzip it **into this folder**. The app finds
   `stockfish*.exe` by itself. If it doesn't, click **Browse…** in the menu and choose the file.
3. Double-click **run.bat**. It installs the `chess` package, starts the analyzer and opens
   it in your browser (at `http://127.0.0.1:8765`). Keep the black console window open while
   you use it. Closing it quits the app.

(Manual way: `pip install -r requirements.txt`, then `python chess_analyzer.py`.)
The page is served only to your own computer and works without internet.

## How to use

1. **Menu:** choose the mode, your colour, the thinking time, then press **Start analysis**.
2. **Game screen:**
   - On your turn it shows **Play this: X**, the move your chosen style picks, plus **three options**,
     each with its own arrow on the board:
     - 🟢 **Engine best**: Stockfish's top move. The strongest, but the most "engine-looking".
     - 🟡 **Normal**: a strong move close to the best that a good player would find.
     - 🔴 **Realistic**: a natural, human-looking move (recaptures, development, castling,
       central pawns). It's not always the best, but it looks like a person played it.
     Hover over an option to highlight its arrow, or click it to play it.
   - During the opponent's turn the blue arrow shows their most likely move. You can also
     **premove**: drag your own piece and it plays automatically once the opponent's move is
     entered (if it's still legal).
   - **Your own plan:** hold right-click and drag to draw an orange arrow, right-click a square
     to mark it red, and left-click the board to clear them.
   - **Sounds:** put the sound files in the `sound` folder next to `run.bat` (see the
     instructions file inside it). The speaker button in the top bar mutes or unmutes.
   - Type the move you actually played (`e4`, `Nf3`, `O-O`, `exd5`, `e7e8=Q`, or `e2e4`) and
     press Enter. You can also drag the piece, click it and then click the square, or press
     **Play suggestion**.
   - On the opponent's turn it shows their most likely move. Enter what they actually played.
   - After each move it rates the move (Best / Good / Inaccuracy / Mistake / Blunder).
   - **Undo** (or Ctrl+Z) takes back one move. **Reset** (click twice to confirm) starts the game again from the beginning with the same settings. **Flip sides** switches which colour you play (the board turns so your pieces are at the bottom, and the suggestions and predictions swap). Click it again to switch back. **New game** returns to the menu.

## Review, report and tools

- **Review the game:** click any move in the move list, or use the ← → arrow keys
  (Home / End jump to the start / the live position). Moving forward plays that move's sound.
  Click the board or press **Back to live** to return.
- **Move quality dots:** every move in the list gets a coloured dot (Best / Good / Inaccuracy /
  Mistake / Blunder), based on how much it changed Stockfish's evaluation.
- **Game report:** an evaluation graph of the whole game (click it to jump to that moment;
  mistakes and blunders are marked) plus a table with each side's accuracy and move counts.
  Accuracy is an estimate built from those move ratings.
- **Captured pieces:** what each side has taken, and who is ahead in material.
- **PGN / FEN:** **Copy PGN** copies the game in the standard format (paste it into chess.com or
  Lichess for their analysis). **Copy FEN** copies the current position. **Load FEN / PGN…**
  starts from any position or game. A loaded game is analysed by Stockfish in the background
  so its graph and ratings fill in.

## The modes

| Mode | What the engine does |
|---|---|
| Lose in a dumb way | Picks moves that are at least 2 pawns worse than the best move (hanging pieces) most of the time, and weak random moves otherwise. |
| Lose in a smart way | Keeps the evaluation about equal until move 18, then aims for a slightly worse score each move. Early on it never plays a move more than 1.5 pawns worse than the best, so the loss comes late and looks natural. |
| Win normally | Picks at random among the top few moves that are within about 0.3 pawns of the best. The top move is the most likely pick, and there is a small chance of an inaccuracy. It still plays forced mates. |
| Win like a grandmaster | Full-strength Stockfish with 1.5× thinking time. If a sacrifice is as good as the best move (within 0.15 pawns), it picks the sacrifice. |
| Random | Secretly picks one of the four modes at the start. Press **Reveal secret mode** to see which one. |

All modes use Stockfish's **MultiPV** analysis: the engine scores several candidate moves at
once, and the mode logic chooses among them.

## Hardware: CPU vs GPU

Stockfish runs on the **CPU only**. Its NNUE network is designed to be fast on processors.
The app gives Stockfish all CPU threads but one (the i5-12xxx has 12–16 threads) and 512 MB of
hash memory. The RTX 2050 is not used. A GPU engine such as **Lc0 (Leela Chess Zero)** could use
it. Lc0 speaks the same UCI protocol, so you can pick `lc0.exe` with **Browse…** and the app
works the same way.

## How the code is organized (for the report)

- `chess_analyzer.py`: a small local web server (Python standard library). It keeps the
  game state (board, move history, analysis) and exposes a JSON API (`/api/start`,
  `/api/move`, `/api/undo`, `/api/state`, …).
- `brain.py` → `Brain`: starts the engine through UCI (`python-chess`), sets the threads and hash, runs
  MultiPV analysis, and contains one selection function per mode (`_lose_dumb`, `_lose_smart`,
  `_win_normal`, `_win_smart`).
- `web/`: the interface in HTML, CSS and JavaScript.
  - `app.css` is a dark theme built on CSS custom properties. Change `--accent` or the
    `--sq-light` / `--sq-dark` board colours or `--mark-arrow` (your plan arrows) at the top of the file to restyle everything.
  - `app.js` draws the board and compares each new position with the previous one, so moved
    pieces slide into place (castling and undo included). It also handles drag-and-drop,
    the arrows and the eval bar.
  - `pieces/` holds the 12 piece images, cut from the provided high-resolution sprite sheet (256 px each).
- The engine runs in a background thread on the server and the page polls for the result,
  so the interface never freezes. Animations turn off automatically for people who have
  reduced motion enabled.
