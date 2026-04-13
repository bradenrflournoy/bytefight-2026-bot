# bytefight-2026-bot

A ByteFight 2026 agent for **King of the Hill** that plays a “safe aggression” style:
- avoids losing collisions,
- prioritizes taking/denying hills,
- opportunistically attacks when it can win,
- paints tactically to secure hill control and expand territory.

Read more at the [docs page](https://bytefight.org/game-docs/bf_2026/game.html).

This bot did not win the tournament, but it represents substantial iteration on strategy, safety logic, and map-specific behavior.

## Game context (ByteFight 2026)
ByteFight 2026 is a turn-based territory control game where each turn you must take at least one **Move** action (Regular / Erase / Beacon travel), and you may also take multiple **Paint** actions, all constrained by stamina.
Key mechanics the bot is designed around:
- **Collisions**: if both players try to occupy the same cell, the winner is determined by **cell control**, otherwise the **initiator** wins; the loser is destroyed.
- **Multiple moves**: 2nd move costs +10 stamina, 3rd +20, etc.
- **Paint** costs stamina (15) and can be done multiple times per turn.
- **Erasing** costs stamina (40) and removes all paint layers from the stepped tile.
- Win/tiebreakers prioritize **Hills Controlled**, then **Cells Controlled**, then **Remaining Compute Time**.

## Strategy overview

### 1) “Safe moves” first (collision-aware)
Before choosing actions, the bot computes a set of tiles the opponent can likely reach soon, then filters out moves that would allow the opponent to collision-kill it next turn.
It treats moves as safe when:
- the destination is **our controlled cell** (we win collisions there),
- or a neutral/enemy cell that the opponent **cannot reach**,
- with a “comeback mode” exception that allows contested neutral hill entries when behind on hill control.

This directly targets the ByteFight collision rules (control wins collisions; if not controlled, initiator wins).

### 2) Hill-first objective selection (“focus hill”)
The bot identifies all hill cells on the map each turn and tracks a `focus_hill_id` to avoid dithering.
Priority logic:
- If we’ve partially started a hill, it becomes immediate focus.
- If a focused hill becomes controlled, it drops focus and avoids immediately re-focusing it (recent-hill memory).

### 3) Attacks and “kills” when allowed
Within the safe move set, the bot tries (in order):
1. **Direct collision attack**: move onto the opponent’s cell when it’s not opponent-controlled (so we don’t lose the collision).
2. **Kill move**: step into a contested cell the opponent can also reach, but only when the tile is ours or neutral (still avoiding opponent-controlled tiles).

### 4) Dominance guard (anti-snowball)
If the opponent controls a large fraction of hills, the bot shifts to aggressively path toward enemy-controlled hill cells to disrupt dominance.

### 5) Map-type detection + maze anti-camping behavior
The bot detects specific maps by board size + hill-size signature and changes behavior (e.g., “maze” has special forced-rotation behavior to avoid camping).

### 6) Painting policy (hill-aware, stamina-aware)
After moving, the bot paints adjacent cells with priorities:
- finish focused hill boundary cells,
- deny enemy control on hill cells,
- otherwise paint limited neutral expansion.
It also includes a stamina safeguard to avoid wasting paint on already-owned non-hill tiles.

This aligns with ByteFight’s rule that you can take multiple paint actions per turn (each costing stamina).

### 7) Optional second move (if stamina allows)
If stamina is healthy, the bot may take a second move in the same turn (respecting extra move cost), then paint again.

## What this bot intentionally does NOT do (yet)
- **Beacon strategy**: the controller currently requests only **non-beacon moves** (Regular + Erase), so it does not use beacon placement or beacon travel as part of its strategy.
  (The codebase includes beacon legality checks in `PlayerBoard`, but the high-level controller doesn’t select beacon actions.)

## Implementation notes

### Key components
- `controller.py`: main decision logic (bid + play), hill focus, safety filtering, BFS targeting, painting priorities.
- `player_board.py`: wrapper around the official `game` objects for legality checks, copying/forecasting, and helper move generation.

### Bidding strategy
The bot bids more on smaller boards and less on larger ones:
- size ≤ 11 → 55
- size ≤ 17 → 45
- otherwise → 40

## Running / Using
This repo is meant as a portfolio mirror of a ByteFight submission. To run a full match locally, you’ll need the ByteFight 2026 engine package and runner environment described in the official docs.
