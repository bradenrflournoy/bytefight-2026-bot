from collections.abc import Callable
from collections import deque
from game import *
from .player_board import PlayerBoard


POWERUP_THRESHOLD = 70
DOMINANCE_RATIO = 0.60
BID_AMOUNT = 40
MEMORY = 8
BACKTRACK_PENALTY = 60.0
HILL_STAY_LIMIT = 6
RECENT_HILL_MEMORY = 3
SECOND_MOVE_STAMINA_BUFFER = 20
MAZE_FORCE_ROTATE_TURNS = 3
MAZE_CHOKEPOINT_RISK = False


class PlayerController:

    def __init__(self, player_parity: int, time_left: Callable):
        self.last_loc = None
        self.history: deque = deque(maxlen=MEMORY)
        self.turn = 0
        self.focus_hill_id = None
        self.focus_hill_turns = 0
        self.recent_hills: deque = deque(maxlen=RECENT_HILL_MEMORY)
        self.map_kind = None

    def bid(self, board: Board, player_parity: int, time_left: Callable) -> int:
        size = board.board_size.r
        if size <= 11:
            return 55
        if size <= 17:
            return 45
        return BID_AMOUNT

    def play(self, board: Board, player_parity: int, time_left: Callable):
        self.turn += 1
        pb = PlayerBoard(board, player_parity)
        player = pb.get_player()
        loc, stamina = player.loc, player.stamina

        all_moves = pb.get_valid_non_beacon_moves()
        if not all_moves:
            return []

        hills = self._hills(pb)
        if self.map_kind is None:
            self.map_kind = self._detect_map(pb, hills)
        self._update_focus(pb, hills, loc)

        opp_reachable = self._opp_reachable(pb)

        safe_moves = [m for m in all_moves if self._is_safe(pb, hills, loc, m, opp_reachable)]
        safe_nb = [m for m in safe_moves if self._dest(loc, m) != self.last_loc]
        working_moves = safe_nb if safe_nb else (safe_moves if safe_moves else all_moves)

        actions = []
        m1 = self._pick(pb, hills, working_moves, opp_reachable, loc, stamina)
        if m1 is None:
            m1 = working_moves[0]
        actions.append(m1)

        pb1 = pb.get_copy()
        pb1.apply_action(m1, moves_this_turn=0)
        p1 = pb1.get_player()
        loc1, stamina1 = p1.loc, p1.stamina
        if pb1.board.cells[loc1.r][loc1.c].powerup:
            stamina1 = min(stamina1 + GameConstants.STAMINA_POWERUP_AMOUNT, p1.max_stamina)

        hills1 = self._hills(pb1)
        paints, stamina1 = self._paint_adj(pb1, hills1, loc1, stamina1)
        actions.extend(paints)

        self.history.append(loc)
        self.last_loc = loc

        cost2 = GameConstants.EXTRA_MOVE_COST
        if stamina1 >= cost2 + SECOND_MOVE_STAMINA_BUFFER + GameConstants.PAINT_STAMINA_COST:
            hills2 = self._hills(pb1)
            all_moves2 = pb1.get_valid_non_beacon_moves(moves_this_turn=1)
            opp_reachable2 = self._opp_reachable(pb1)
            safe2 = [m for m in all_moves2 if self._is_safe(pb1, hills2, loc1, m, opp_reachable2)]
            safe2_nb = [m for m in safe2 if self._dest(loc1, m) != loc]
            working2 = safe2_nb if safe2_nb else (safe2 if safe2 else all_moves2)
            if working2:
                m2 = self._pick(pb1, hills2, working2, opp_reachable2, loc1, stamina1)
                if m2 is not None:
                    actions.append(m2)
                    pb2 = pb1.get_copy()
                    pb2.apply_action(m2, moves_this_turn=1)
                    p2 = pb2.get_player()
                    loc2, stamina2 = p2.loc, p2.stamina
                    if pb2.board.cells[loc2.r][loc2.c].powerup:
                        stamina2 = min(stamina2 + GameConstants.STAMINA_POWERUP_AMOUNT, p2.max_stamina)
                    hills3 = self._hills(pb2)
                    paints2, _ = self._paint_adj(pb2, hills3, loc2, stamina2)
                    actions.extend(paints2)

        return actions

    # ── Safety ────────────────────────────────────────────────────────────────

    def _dest(self, loc: Location, m) -> Location:
        dr, dc = m.direction.value
        return Location(loc.r + dr, loc.c + dc)

    def _we_own(self, pb: PlayerBoard, loc: Location) -> bool:
        cell = pb.board.cells[loc.r][loc.c]
        if cell.beacon_parity == pb.player_parity:
            return True
        return cell.paint_value != 0 and Parity.owned(cell.paint_value, pb.player_parity)

    def _they_own(self, pb: PlayerBoard, loc: Location) -> bool:
        cell = pb.board.cells[loc.r][loc.c]
        if cell.beacon_parity == pb.opponent_parity:
            return True
        return cell.paint_value != 0 and Parity.owned(cell.paint_value, pb.opponent_parity)

    def _is_safe(self, pb: PlayerBoard, hills: dict, loc: Location, m, opp_reachable: set) -> bool:
        if self._move_leads_to_collision_loss(pb, loc, m):
            return False

        nl = self._dest(loc, m)

        # Our controlled cell: safe, we win collisions there.
        if self._we_own(pb, nl):
            return True

        # Enemy-controlled cell: only safe if they cannot also reach it.
        if self._they_own(pb, nl):
            return nl not in opp_reachable

        # Neutral cell: safe if they cannot also reach it.
        if nl not in opp_reachable:
            return True

        # Comeback mode: if we're behind on hills, allow contested neutral entries
        # that help us contest a hill, but still never enemy-controlled tiles.
        our_hills = sum(1 for h in hills.values() if h['we_control'])
        their_hills = sum(1 for h in hills.values() if h['they_control'])

        if their_hills > our_hills:
            cell = pb.board.cells[nl.r][nl.c]

            # Neutral hill cells are allowed when behind.
            if cell.hill_id:
                return True

            # Also allow neutral cells adjacent to the focused hill when behind.
            if self.focus_hill_id in hills:
                for hloc in hills[self.focus_hill_id]['cells']:
                    if abs(nl.r - hloc.r) + abs(nl.c - hloc.c) == 1:
                        return True

        return False

    def _move_leads_to_collision_loss(self, pb: PlayerBoard, loc: Location, m) -> bool:
        # Simulate the move and determine whether the opponent can next-turn collision-kill us.
        pb_next = pb.get_copy()
        ok = pb_next.apply_action(m, moves_this_turn=0)
        if not ok:
            return True

        if pb_next.get_player().is_dead():
            return True

        if pb_next.get_opponent().is_dead():
            return False

        nl = self._dest(loc, m)
        dest_owner = pb_next.board.cells[nl.r][nl.c].owner_parity

        # If after our move we don't own the target cell, we can be killed by a collision from opponent.
        if dest_owner != pb_next.get_player().parity:
            opp_reachable_next = self._opp_reachable(pb_next)
            if nl in opp_reachable_next:
                return True

        return False

    def _opp_reachable(self, pb: PlayerBoard) -> set:
        opp = pb.get_opponent()
        opp_loc = opp.loc
        opp_stamina = opp.stamina

        best = {opp_loc: opp_stamina}
        queue = deque([(opp_loc, opp_stamina, 0)])
        reachable = {opp_loc}

        while queue:
            cur, stamina_here, moves_used = queue.popleft()
            if best.get(cur, -1) > stamina_here:
                continue
            next_cost = GameConstants.EXTRA_MOVE_COST * moves_used
            if stamina_here < next_cost:
                continue
            stamina_after = stamina_here - next_cost
            for nb in cur.neighbors():
                if pb.board.oob(nb) or pb.board.cells[nb.r][nb.c].is_wall:
                    continue
                if stamina_after > best.get(nb, -1):
                    best[nb] = stamina_after
                    reachable.add(nb)
                    queue.append((nb, stamina_after, moves_used + 1))

        return reachable

    # ── Strategy ──────────────────────────────────────────────────────────────

    def _pick(self, pb: PlayerBoard, hills: dict, moves, opp_reachable: set, loc: Location, stamina: int):
        total = len(hills)
        their_count = sum(1 for h in hills.values() if h['they_control'])

        opp_loc = pb.get_opponent().loc

        # 1. Direct attack by collision: move into opponent cell when allowed.
        for m in moves:
            nl = self._dest(loc, m)
            if nl == opp_loc and not self._they_own(pb, nl):
                return m

        # 2. Kill: step onto our cell or empty cell the opponent can also reach
        for m in moves:
            nl = self._dest(loc, m)
            if nl not in opp_reachable:
                continue
            if self._we_own(pb, nl) or not self._they_own(pb, nl):
                cell = pb.board.cells[nl.r][nl.c]
                if self._we_own(pb, nl) or cell.paint_value == 0:
                    return m

        # 2. Dominance guard
        if total > 0 and their_count / total >= DOMINANCE_RATIO:
            targets = {l for h in hills.values() if h['they_control']
                       for l in h['cells'] if self._they_own(pb, l)}
            if targets:
                m = self._bfs(pb, loc, moves, lambda n: n in targets)
                if m:
                    return m

        # 3. Maze-only forced rotation: after holding a hill briefly, stop camping center
        # and force a move toward a different uncontrolled hill.
        if self.map_kind == "maze":
            maze_targets = self._maze_force_targets(pb, hills, loc)
            if maze_targets:
                m = self._bfs(pb, loc, moves, lambda n: n in maze_targets)
                if m:
                    return m

        # 4. Resolve / finish focused or best hill
        # If we already control many hills, prioritize expansion instead
        our_hills = sum(1 for h in hills.values() if h['we_control'])
        hill_focus_ratio = self._hill_focus_ratio()
        if len(hills) == 0 or our_hills < len(hills) * hill_focus_ratio:
            target_cells = self._priority_hill_targets(pb, hills)
            if target_cells:
                m = self._bfs(pb, loc, moves, lambda n: n in target_cells)
                if m:
                    return m

        # 4. Powerup
        if stamina < POWERUP_THRESHOLD:
            m = self._bfs(pb, loc, moves, lambda n: bool(pb.board.cells[n.r][n.c].powerup))
            if m:
                return m

        # 5. Expand to unpainted cells
        m = self._bfs(pb, loc, moves, lambda n: pb.board.cells[n.r][n.c].paint_value == 0)
        if m:
            return m

        # 6. Roam
        return self._roam(pb, loc, moves)

    def _update_focus(self, pb: PlayerBoard, hills: dict, loc: Location):
        if not hills:
            self.focus_hill_id = None
            self.focus_hill_turns = 0
            return

        # Drop focus if it no longer exists, or as soon as we control it.
        if self.focus_hill_id not in hills:
            self.focus_hill_id = None
            self.focus_hill_turns = 0
        elif hills[self.focus_hill_id]['we_control']:
            self.recent_hills.append(self.focus_hill_id)
            self.focus_hill_id = None
            self.focus_hill_turns = 0

        # If we've started a hill but don't control it yet, that hill takes priority immediately.
        partial_hills = []
        for hid, h in hills.items():
            if h['ours'] > 0 and not h['we_control']:
                d = min(abs(loc.r - c.r) + abs(loc.c - c.c) for c in h['cells'])
                partial_hills.append((d, -h['ours'], h['theirs'], hid))

        if partial_hills:
            partial_hills.sort()
            self.focus_hill_id = partial_hills[0][3]
            self.focus_hill_turns = 0
            return

        if self.focus_hill_id is None:
            best_hid, best_score = None, -10**9
            for hid, h in hills.items():
                if hid in self.recent_hills and len(hills) > 1:
                    penalty = 12
                else:
                    penalty = 0
                d = min(abs(loc.r - c.r) + abs(loc.c - c.c) for c in h['cells'])
                score = 0
                if h['theirs'] > 0 and not h['we_control']:
                    score += 80
                if h['ours'] > 0 and not h['we_control']:
                    score += 100
                if not h['we_control'] and not h['they_control']:
                    score += 40
                score += 2 * (len(h['cells']) - h['theirs'])
                score -= 8 * d
                score -= penalty
                if score > best_score:
                    best_score = score
                    best_hid = hid
            self.focus_hill_id = best_hid
            self.focus_hill_turns = 0

        self.focus_hill_turns += 1

    def _priority_hill_targets(self, pb: PlayerBoard, hills: dict):
        if not hills:
            return set()

        # 1. Finish focused hill if possible.
        if self.focus_hill_id in hills:
            h = hills[self.focus_hill_id]
            targets = self._hill_finish_cells(pb, h)
            if targets:
                return targets
            return set()

        # 2. Finish any partially-owned hill.
        best = None
        best_score = -10**9
        for hid, h in hills.items():
            if h['we_control']:
                continue
            if h['ours'] <= 0:
                continue
            score = 100 + 5 * h['ours'] - 6 * h['theirs']
            if score > best_score:
                best_score = score
                best = h
        if best:
            t = self._hill_finish_cells(pb, best)
            if t:
                return t

        # 3. Deny enemy-leaning hill.
        best = None
        best_score = -10**9
        for hid, h in hills.items():
            if h['theirs'] <= 0:
                continue
            t = len(h['cells'])
            score = 8 * h['theirs'] - 3 * h['ours']
            if h['they_control']:
                score += 40
            if h['theirs'] / t >= max(0.0, GameConstants.HILL_CONTROL_THRESHOLD - 0.15):
                score += 35
            if score > best_score:
                best_score = score
                best = h
        if best:
            t = self._hill_deny_cells(pb, best)
            if t:
                return t

        # 4. Best unconquered hill.
        best = None
        best_score = -10**9
        for hid, h in hills.items():
            if h['we_control']:
                continue
            score = 4 * len(h['cells']) - 5 * h['theirs'] + 3 * h['ours']
            if score > best_score:
                best_score = score
                best = h
        if best:
            return self._hill_progress_cells(pb, best)
        return set()

    def _hill_finish_cells(self, pb: PlayerBoard, h: dict) -> set:
        cells = self._ordered_hill_cells(h)
        total = len(h['cells'])

        min_needed = max(
            int(GameConstants.HILL_CONTROL_THRESHOLD * total + 0.999999),
            h['theirs'] + 1,
        )
        need = max(0, min_needed - h['ours'])
        if need <= 0:
            return set()

        out = []
        for l in cells:
            cell = pb.board.cells[l.r][l.c]
            if not self._we_own(pb, l) and cell.beacon_parity == 0:
                out.append(l)
                if len(out) >= need:
                    break

        return set(out)

    def _hill_deny_cells(self, pb: PlayerBoard, h: dict) -> set:
        cells = self._ordered_hill_cells(h)
        out = set()
        for l in cells:
            if self._they_own(pb, l):
                out.add(l)
        # if all enemy cells are deep, at least move into hill neighborhood
        return out if out else self._hill_progress_cells(pb, h)

    def _hill_progress_cells(self, pb: PlayerBoard, h: dict) -> set:
        cells = self._ordered_hill_cells(h)
        out = set()
        for l in cells:
            cell = pb.board.cells[l.r][l.c]
            if cell.beacon_parity == 0:
                out.add(l)
        return out

    def _ordered_hill_cells(self, h: dict):
        # Prefer boundary cells first so we finish/deny hills from the edge
        # instead of orbiting around the middle.
        cell_set = set(h['cells'])
        boundary = []
        interior = []

        for c in h['cells']:
            is_boundary = False
            for n in c.neighbors():
                if n not in cell_set:
                    is_boundary = True
                    break
            if is_boundary:
                boundary.append(c)
            else:
                interior.append(c)

        return boundary + interior
    
    def _detect_map(self, pb: PlayerBoard, hills: dict) -> str:
        rows, cols = pb.board.board_size.r, pb.board.board_size.c
        hill_sizes = tuple(sorted(len(h["cells"]) for h in hills.values()))
        sig = (rows, cols, len(hills), hill_sizes)

        if sig == (31, 31, 5, (6, 6, 8, 8, 8)):
            return "big_spiral"
        if sig == (15, 15, 4, (6, 6, 10, 10)):
            return "disjoint"
        if sig == (31, 31, 7, (4, 4, 5, 5, 5, 9, 9)):
            return "matrix"
        if sig == (31, 31, 6, (3, 3, 3, 3, 3, 3)):
            return "maze"
        if sig == (17, 17, 4, (5, 5, 5, 6)):
            return "spiral"
        if sig == (11, 11, 3, (6, 9, 9)):
            return "test_map"
        if sig == (27, 27, 6, (7, 9, 9, 9, 9, 9)):
            return "the_complex"
        if sig == (21, 21, 5, (1, 6, 6, 9, 9)):
            return "the_temple"

        return "other"

    def _is_chokepoint(self, pb: PlayerBoard, loc: Location) -> bool:
        degree = 0
        for n in loc.neighbors():
            if pb.board.oob(n):
                continue
            if pb.board.cells[n.r][n.c].is_wall:
                continue
            degree += 1
        return degree <= 2

    def _maze_force_targets(self, pb: PlayerBoard, hills: dict, loc: Location) -> set:
        if self.focus_hill_id not in hills:
            return set()

        focused = hills[self.focus_hill_id]

        # Only force rotation after we've already owned the focus hill briefly.
        if not focused['we_control']:
            return set()
        if self.focus_hill_turns < MAZE_FORCE_ROTATE_TURNS:
            return set()

        best = None
        best_score = -10**9

        for hid, h in hills.items():
            if hid == self.focus_hill_id:
                continue
            if h['we_control']:
                continue

            cr = sum(c.r for c in h['cells']) / len(h['cells'])
            cc = sum(c.c for c in h['cells']) / len(h['cells'])
            d = abs(loc.r - cr) + abs(loc.c - cc)

            # On Maze, farther uncontrolled hills are better once center camping begins.
            score = 10 * d + 8 * h['theirs'] - 3 * h['ours']
            if h['they_control']:
                score += 20

            if score > best_score:
                best_score = score
                best = h

        if best is None:
            return set()

        return self._hill_progress_cells(pb, best)

    # ── Hill analysis ─────────────────────────────────────────────────────────

    def _hills(self, pb: PlayerBoard) -> dict:
        hills = {}
        rows, cols = pb.board.board_size.r, pb.board.board_size.c
        thresh = GameConstants.HILL_CONTROL_THRESHOLD
        for r in range(rows):
            for c in range(cols):
                cell = pb.board.cells[r][c]
                hid = cell.hill_id
                if not hid:
                    continue
                if hid not in hills:
                    hills[hid] = {'cells': [], 'ours': 0, 'theirs': 0}
                l = Location(r, c)
                hills[hid]['cells'].append(l)
                if self._we_own(pb, l):
                    hills[hid]['ours'] += 1
                elif self._they_own(pb, l):
                    hills[hid]['theirs'] += 1
        for h in hills.values():
            t = len(h['cells'])
            h['we_control'] = h['ours'] > h['theirs'] and h['ours'] / t >= thresh
            h['they_control'] = h['theirs'] > h['ours'] and h['theirs'] / t >= thresh
        return hills

    # ── BFS ───────────────────────────────────────────────────────────────────

    def _bfs(self, pb: PlayerBoard, start: Location, moves, pred):
        move_map = {}
        for m in moves:
            nl = self._dest(start, m)
            if not pb.board.oob(nl) and not pb.board.cells[nl.r][nl.c].is_wall:
                move_map.setdefault(nl, m)

        visited = {start}
        queue = deque()
        for nl, m in move_map.items():
            if pred(nl):
                return m
            visited.add(nl)
            queue.append((nl, m))

        while queue:
            cur, fm = queue.popleft()
            for n in cur.neighbors():
                if n in visited or pb.board.oob(n) or pb.board.cells[n.r][n.c].is_wall:
                    continue
                visited.add(n)
                if pred(n):
                    return fm
                queue.append((n, fm))
        return None

    # ── Roam ──────────────────────────────────────────────────────────────────

    def _roam(self, pb: PlayerBoard, loc: Location, moves):
        move_map = {}
        for m in moves:
            nl = self._dest(loc, m)
            if not pb.board.oob(nl) and not pb.board.cells[nl.r][nl.c].is_wall:
                move_map.setdefault(nl, m)
        if not move_map:
            return None

        visited = {loc}
        queue = deque()
        cell_data = {}
        for nl, m in move_map.items():
            visited.add(nl)
            cell_data[nl] = (m, 1)
            queue.append((nl, m, 1))

        while queue:
            cur, fm, d = queue.popleft()
            for n in cur.neighbors():
                if n in visited or pb.board.oob(n) or pb.board.cells[n.r][n.c].is_wall:
                    continue
                visited.add(n)
                cell_data[n] = (fm, d + 1)
                queue.append((n, fm, d + 1))

        recent = set(self.history)
        best_score, best_move = -float('inf'), None
        for nl, (fm, d) in cell_data.items():
            s = self._cell_score(pb, nl) - d * 0.5
            if nl in recent:
                s -= BACKTRACK_PENALTY
            # hard discourage simple 2-cycles
            if self.last_loc and nl == self.last_loc:
                s -= BACKTRACK_PENALTY * 2
            if s > best_score:
                best_score, best_move = s, fm
        return best_move

    def _cell_score(self, pb: PlayerBoard, loc: Location) -> float:
        cell = pb.board.cells[loc.r][loc.c]
        is_hill = bool(cell.hill_id)
        ours = self._we_own(pb, loc)
        theirs = self._they_own(pb, loc)
        unpainted = cell.paint_value == 0

        if is_hill and unpainted:
            score = 100
        elif is_hill and theirs:
            score = 80
        elif is_hill and not ours:
            score = 60
        elif is_hill:
            score = 20
        elif unpainted:
            score = 30
        elif theirs:
            score = 10
        else:
            score = 5

        if cell.powerup:
            score += 50
        if self.last_loc and loc == self.last_loc:
            score -= 20
        return score

    # ── Painting ──────────────────────────────────────────────────────────────

    def _paint_adj(self, pb: PlayerBoard, hills: dict, loc: Location, stamina: int):
        actions = []
        candidates = []
        focused_cells = set()
        if self.focus_hill_id in hills:
            focused_cells = self._hill_finish_cells(pb, hills[self.focus_hill_id])

        for dr, dc in [(-1, 0), (1, 0), (0, -1), (0, 1)]:
            n = Location(loc.r + dr, loc.c + dc)
            if pb.board.oob(n):
                continue
            cell = pb.board.cells[n.r][n.c]
            if cell.is_wall or cell.beacon_parity != 0:
                continue
            if self._they_own(pb, n):
                continue
            # Main stamina fix: never reinforce our non-hill paint.
            if self._we_own(pb, n) and not cell.hill_id:
                continue
            if self._we_own(pb, n) and abs(cell.paint_value) >= GameConstants.MAX_PAINT_VALUE:
                continue

            pri = -1
            if n in focused_cells and not self._we_own(pb, n):
                pri = 20
            elif cell.hill_id and not self._we_own(pb, n):
                h = hills.get(cell.hill_id)
                if h:
                    total = len(h['cells'])
                    min_needed = max(
                        int(GameConstants.HILL_CONTROL_THRESHOLD * total + 0.999999),
                        h['theirs'] + 1,
                    )
                    if h['ours'] < min_needed:
                        pri = 16
                    else:
                        continue
                else:
                    continue
            elif cell.hill_id and self._we_own(pb, n):
                h = hills.get(cell.hill_id)
                if h:
                    total = len(h['cells'])
                    min_needed = max(
                        int(GameConstants.HILL_CONTROL_THRESHOLD * total + 0.999999),
                        h['theirs'] + 1,
                    )
                    if h['ours'] < min_needed:
                        pri = 5
                    else:
                        continue
                else:
                    continue
            elif cell.paint_value == 0:
                if self.map_kind == "maze" and self.focus_hill_turns >= MAZE_FORCE_ROTATE_TURNS:
                    pri = -1
                else:
                    pri = 4

            if pri >= 0:
                candidates.append((pri, len(candidates), n))

        candidates.sort(reverse=True)
        for pri, _i, n in candidates:
            if stamina < GameConstants.PAINT_STAMINA_COST:
                break
            # keep off-hill paint very limited
            if pri < 10 and len(actions) >= 1:
                break
            actions.append(Action.Paint(n))
            stamina -= GameConstants.PAINT_STAMINA_COST
            pb.apply_action(Action.Paint(n))
        return actions, stamina

    # ── Helpers ───────────────────────────────────────────────────────────────

    def commentate(self, board: Board, player_parity: int, time_left: Callable) -> str:
        pb = PlayerBoard(board, player_parity)
        hills = self._hills(pb)
        ours = sum(1 for h in hills.values() if h['we_control'])
        theirs = sum(1 for h in hills.values() if h['they_control'])
        return f"T{self.turn} hills={ours}v{theirs}/{len(hills)} focus={self.focus_hill_id} stamina={pb.get_player().stamina}"
    
    def _hill_focus_ratio(self) -> float:
        if self.map_kind == "big_spiral":
            return 0.80
        if self.map_kind == "disjoint":
            return 0.65
        if self.map_kind == "matrix":
            return 0.75
        if self.map_kind == "maze":
            return 0.85
        if self.map_kind == "spiral":
            return 0.80
        if self.map_kind == "test_map":
            return 0.90
        if self.map_kind == "the_complex":
            return 0.75
        if self.map_kind == "the_temple":
            return 0.80
        return 0.60
