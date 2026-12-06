import search
import math
import itertools
import heapq
from bisect import bisect_left
from functools import lru_cache
from collections import deque
from time import perf_counter


ids = ["212268379", "211579644"]


class SpiderManProblem(search.Problem):
    """This class implements the Spider-Man web-swinging problem according to the
    problem description file."""

    def __init__(self, initial):
        """Build the static city data and the initial search state."""
        setup_deadline = perf_counter() + 2.0
        city_map = initial["map"]
        heights = initial["heights"]
        spiderman = initial["spiderman"]
        swing_range = spiderman["swing_range"]
        self.swing_range = swing_range
        self.max_web_fluid = spiderman["max_web_fluid"]
        self.villain_damage = spiderman["villain_damage"]

        # Sentinel-padded flat height grid: -1 marks impassable tiles and borders.
        rows = len(city_map)
        cols = len(city_map[0])
        stride = cols + 1
        grid_h = []
        extend = grid_h.extend
        destination = None
        for r, (row_tiles, row_heights) in enumerate(zip(city_map, heights)):
            extend([h if t != "I" else -1 for t, h in zip(row_tiles, row_heights)])
            grid_h.append(-1)
            if destination is None and "D" in row_tiles:
                destination = (r, row_tiles.index("D"))
        extend([-1] * stride)

        self._rows = rows
        self._cols = cols
        self._stride = stride
        self._grid_h = grid_h
        self.destination = destination
        self._dest_cell = destination[0] * stride + destination[1]
        self._swing_cache: dict[tuple[int, int], tuple[tuple[tuple[int, int], int], ...]] = {}
        self._swing_costs_cache = None
        self._min_swings_to_goal = None

        self.villain_cycles: dict[str, tuple[tuple[int, int], ...]] = {}
        self._villain_cell_cycles: tuple[tuple[int, ...], ...] = ()
        cell_cycles = []
        for name, patrol in initial["villains"].items():
            path = tuple(tuple(location) for location in patrol)
            # Walk back along the same path without repeating the endpoints.
            cycle = path + path[-2:0:-1]
            self.villain_cycles[name] = cycle
            cell_cycles.append(tuple(r * stride + c for r, c in cycle))
        self._villain_cell_cycles = tuple(cell_cycles)
        self.patrol_period = math.lcm(*(len(cycle) for cycle in self.villain_cycles.values()))
        self._villain_damage_by_phase: dict[int, dict[tuple[int, int], int]] = {}
        self._villain_damage_cell_by_phase: dict[int, dict[int, int]] = {}
        self._cell_swing_cache: dict[int, tuple[tuple[int, int], ...]] = {}

        self.web_caches = {
            tuple(cache["location"]): (index, cache["refill_amount"], cache["cooldown"])
            for index, cache in enumerate(initial["web_caches"])
        }
        self._caches_by_cell = {
            r * stride + c: info for (r, c), info in self.web_caches.items()
        }

        # State fields: location, web fluid, patrol phase, cache cooldowns, finished.
        start_loc = tuple(spiderman["starting_location"])
        start_fluid = spiderman["starting_web_fluid"]
        initial_state = (
            start_loc,
            start_fluid,
            0,
            (0,) * len(self.web_caches),
            False,
        )
        super().__init__(initial_state)

        self._cache_estimate = None
        self._trivially_unsolvable = False
        if start_loc == destination:
            self._table_tier = 3
            self._fluid_table = None
            return

        # Fast-fail if Spider-Man cannot legally leave the start tile or nothing can enter the goal.
        start_cache = self.web_caches.get(start_loc)
        max_start_fluid = (
            self.max_web_fluid
            if (start_cache is not None and start_cache[1] > 0)
            else start_fluid
        )
        if not any(cost <= max_start_fluid for _, cost in self._tile_swings(start_loc)):
            self._trivially_unsolvable = True
            self._table_tier = 3
            self._fluid_table = None
            return
        if not self._has_incoming_swing_to_dest():
            self._trivially_unsolvable = True
            self._table_tier = 3
            self._fluid_table = None
            return

        # Byte distances cover costs 0..254. Keep the existing budgeted solver
        # for small maps and for inputs whose cache tables would grow too large.
        sites = len(self.web_caches) + 1
        if (rows * cols >= 256 and self.max_web_fluid <= 254
                and sites * len(grid_h) <= 8_000_000 and sites * sites <= 100_000):
            try:
                planner = _CachePlanner(self, setup_deadline)
            except _TableBudgetReached:
                pass
            else:
                self._fluid_table = None
                self._cache_estimate = planner.estimate
                return

        self._table_tier = 1
        try:
            self._fluid_table = _FluidTable(self, setup_deadline, track_cooldowns=True)
        except _TableBudgetReached:
            self._fallback_to_tier2()

    def _has_incoming_swing_to_dest(self) -> bool:
        """Return True if at least one passable tile can swing onto destination within max_web_fluid."""
        grid_h = self._grid_h
        stride = self._stride
        dest_cell = self._dest_cell
        ht = grid_h[dest_cell]
        cap = self.max_web_fluid
        reach = self.swing_range
        for step in (-stride, stride, -1, 1):
            pos = dest_cell
            for d in range(1, reach + 1):
                pos += step
                hs = grid_h[pos]
                if hs < 0:
                    break
                if d + (ht - hs if ht > hs else 0) <= cap:
                    return True
        return False

    def _tile_swings(self, location: tuple[int, int]):
        """Lazily compute and cache legal (target, cost) swings from one tile."""
        swings = self._swing_cache.get(location)
        if swings is not None:
            return swings
        r, c = location
        stride = self._stride
        grid_h = self._grid_h
        cell = r * stride + c
        h0 = grid_h[cell]
        reach = self.swing_range
        result = []
        pos = cell
        for d in range(1, reach + 1):
            pos -= stride
            hs = grid_h[pos]
            if hs < 0:
                break
            result.append(((r - d, c), d + (hs - h0 if hs > h0 else 0)))
        pos = cell
        for d in range(1, reach + 1):
            pos += stride
            hs = grid_h[pos]
            if hs < 0:
                break
            result.append(((r + d, c), d + (hs - h0 if hs > h0 else 0)))
        pos = cell
        for d in range(1, reach + 1):
            pos -= 1
            hs = grid_h[pos]
            if hs < 0:
                break
            result.append(((r, c - d), d + (hs - h0 if hs > h0 else 0)))
        pos = cell
        for d in range(1, reach + 1):
            pos += 1
            hs = grid_h[pos]
            if hs < 0:
                break
            result.append(((r, c + d), d + (hs - h0 if hs > h0 else 0)))
        swings = tuple(result)
        self._swing_cache[location] = swings
        return swings

    @property
    def swing_costs(self):
        """Lazily build the full adjacency dict only if accessed externally."""
        if self._swing_costs_cache is None:
            grid_h = self._grid_h
            stride = self._stride
            costs = {}
            for r in range(self._rows):
                base = r * stride
                for c in range(self._cols):
                    if grid_h[base + c] >= 0:
                        loc = (r, c)
                        costs[loc] = dict(self._tile_swings(loc))
            self._swing_costs_cache = costs
        return self._swing_costs_cache

    def _fallback_to_tier2(self):
        """Fall back from full cooldown table to 0-timer fluid table, or terrain BFS."""
        if self._table_tier >= 2:
            self._table_tier = 3
            self._fluid_table = None
            return
        self._table_tier = 2
        try:
            self._fluid_table = _FluidTable(self, perf_counter() + 1.0, track_cooldowns=False)
        except _TableBudgetReached:
            self._table_tier = 3
            self._fluid_table = None

    @property
    def min_swings_to_goal(self):
        """Lazily compute backward BFS swing distances only if needed as fallback."""
        if self._min_swings_to_goal is None:
            grid_h = self._grid_h
            stride = self._stride
            capacity = self.max_web_fluid
            reach = self.swing_range
            dest_cell = self._dest_cell
            distances = {self.destination: 0}
            seen = {dest_cell}
            frontier = deque([(dest_cell, self.destination[0], self.destination[1], 0)])
            while frontier:
                cell, r, c, dist = frontier.popleft()
                ht = grid_h[cell]
                next_swings = dist + 1
                for dr, dc, step in ((-1, 0, -stride), (1, 0, stride), (0, -1, -1), (0, 1, 1)):
                    pos = cell
                    for d in range(1, reach + 1):
                        pos += step
                        hs = grid_h[pos]
                        if hs < 0:
                            break
                        if pos not in seen and d + (ht - hs if ht > hs else 0) <= capacity:
                            seen.add(pos)
                            sr, sc = r + dr * d, c + dc * d
                            distances[(sr, sc)] = next_swings
                            frontier.append((pos, sr, sc, next_swings))
            self._min_swings_to_goal = distances
        return self._min_swings_to_goal

    def _cell_swings(self, cell: int):
        """Lazily compute and cache legal (target_cell, cost) swings from a flat cell ID."""
        swings = self._cell_swing_cache.get(cell)
        if swings is not None:
            return swings
        stride = self._stride
        grid_h = self._grid_h
        h0 = grid_h[cell]
        reach = self.swing_range
        result = []
        for step in (-stride, stride, -1, 1):
            pos = cell
            for d in range(1, reach + 1):
                pos += step
                hs = grid_h[pos]
                if hs < 0:
                    break
                result.append((pos, d + (hs - h0 if hs > h0 else 0)))
        swings = tuple(result)
        self._cell_swing_cache[cell] = swings
        return swings

    def _villain_damage_cell_at_phase(self, phase: int) -> dict[int, int]:
        """Lazily cache total villain damage per flat cell ID for a given patrol phase."""
        damage_map = self._villain_damage_cell_by_phase.get(phase)
        if damage_map is None:
            damage_map = {}
            dmg = self.villain_damage
            for cycle in self._villain_cell_cycles:
                cell = cycle[phase % len(cycle)]
                damage_map[cell] = damage_map.get(cell, 0) + dmg
            self._villain_damage_cell_by_phase[phase] = damage_map
        return damage_map

    def _exact_h_cell(self, cell: int, fluid: int, active_cd: tuple[tuple[int, int], ...]):
        """Estimate remaining turns from a flat cell ID and sparse active cooldowns."""
        if cell == self._dest_cell:
            return 1
        if self._trivially_unsolvable:
            return math.inf
        if self._cache_estimate is not None:
            return self._cache_estimate(cell, fluid, active_cd)
        while self._fluid_table is not None:
            try:
                return self._fluid_table.travel_turns_cell(cell, fluid, active_cd) + 1
            except _TableBudgetReached:
                self._fallback_to_tier2()
        stride = self._stride
        return self.min_swings_to_goal.get((cell // stride, cell % stride), math.inf) + 1

    def _villain_damage_at_phase(self, phase: int) -> dict[tuple[int, int], int]:
        """Lazily cache total villain damage per tile for a given patrol phase."""
        damage_map = self._villain_damage_by_phase.get(phase)
        if damage_map is None:
            damage_map = {}
            dmg = self.villain_damage
            for cycle in self.villain_cycles.values():
                tile = cycle[phase % len(cycle)]
                damage_map[tile] = damage_map.get(tile, 0) + dmg
            self._villain_damage_by_phase[phase] = damage_map
        return damage_map

    def actions(self, state: tuple[tuple[int, int], int, int, tuple[int, ...], bool]) -> list[tuple]:
        """Return the valid actions that can be executed in the given state."""
        location, _, _, cooldowns, finished = state
        if finished:
            return []

        candidates = [("swing", target) for target, _ in self._tile_swings(location)]
        candidates.append(("wait",))
        cache = self.web_caches.get(location)
        if cache is not None and cooldowns[cache[0]] == 0:
            candidates.append(("refill",))
        if location == self.destination:
            candidates.append(("finish",))

        return [action for action in candidates if self.result(state, action) is not None]

    def result(self, state, action):
        """Apply a candidate action, returning None if the fluid would go below zero."""
        location, fluid, patrol_phase, cooldowns, _ = state
        action_name = action[0]
        if action_name == "finish":
            return (location, fluid, patrol_phase, cooldowns, True)

        next_cooldowns = [max(0, remaining - 1) for remaining in cooldowns]
        if action_name == "swing":
            target = action[1]
            r, c = location
            tr, tc = target
            stride = self._stride
            grid_h = self._grid_h
            h0 = grid_h[r * stride + c]
            h1 = grid_h[tr * stride + tc]
            fluid -= abs(tr - r) + abs(tc - c) + (h1 - h0 if h1 > h0 else 0)
            location = target
        elif action_name == "refill":
            index, amount, cooldown = self.web_caches[location]
            fluid = min(self.max_web_fluid, fluid + amount)
            next_cooldowns[index] = cooldown

        next_phase = (patrol_phase + 1) % self.patrol_period
        fluid -= self._villain_damage_at_phase(next_phase).get(location, 0)

        if fluid < 0:
            return None
        return (location, fluid, next_phase, tuple(next_cooldowns), False)

    def _search_successors(self, state):
        """Yield non-dominated legal (action, next_state) pairs in a single pass for A*."""
        location, fluid, patrol_phase, cooldowns, finished = state
        if finished:
            return
        if location == self.destination:
            yield (("finish",), (location, fluid, patrol_phase, cooldowns, True))
            return

        next_phase = (patrol_phase + 1) % self.patrol_period
        damage_at_next = self._villain_damage_at_phase(next_phase)
        has_cooldown = any(cooldowns)
        if has_cooldown:
            dec_cooldowns = tuple(remaining - 1 if remaining > 0 else 0 for remaining in cooldowns)
        else:
            dec_cooldowns = cooldowns

        for target, cost in self._tile_swings(location):
            next_fluid = fluid - cost - damage_at_next.get(target, 0)
            if next_fluid >= 0:
                yield (("swing", target), (target, next_fluid, next_phase, dec_cooldowns, False))

        location_damage = damage_at_next.get(location, 0)
        if self.patrol_period > 1 or has_cooldown:
            wait_fluid = fluid - location_damage
            if wait_fluid >= 0:
                yield (("wait",), (location, wait_fluid, next_phase, dec_cooldowns, False))

        if fluid < self.max_web_fluid:
            cache = self.web_caches.get(location)
            if cache is not None and cooldowns[cache[0]] == 0:
                index, amount, cooldown = cache
                refill_fluid = min(self.max_web_fluid, fluid + amount) - location_damage
                if refill_fluid >= 0:
                    refill_cooldowns = dec_cooldowns[:index] + (cooldown,) + dec_cooldowns[index + 1:]
                    yield (("refill",), (location, refill_fluid, next_phase, refill_cooldowns, False))

    def goal_test(self, state):
        """Return True once Spider-Man has executed the finish action."""
        return state[-1]

    def h(self, node):
        """Estimate turns to finish from this location with the available web fluid."""
        location, fluid, _, cooldowns, finished = node.state
        if finished:
            return 0
        if location == self.destination:
            return 1
        if self._trivially_unsolvable:
            return math.inf
        if self._cache_estimate is not None:
            cell = location[0] * self._stride + location[1]
            active = tuple((i, rem) for i, rem in enumerate(cooldowns) if rem)
            return self._cache_estimate(cell, fluid, active)
        while self._fluid_table is not None:
            try:
                return self._fluid_table.travel_turns(location, fluid, cooldowns) + 1
            except _TableBudgetReached:
                self._fallback_to_tier2()
        return self.min_swings_to_goal.get(location, math.inf) + 1


class _TableBudgetReached(Exception):
    """Use the terrain estimate when the optional fluid table exceeds its budget."""


class _Terrain:
    """Reverse swing and fluid distances. Each bit represents a passable tile."""

    @staticmethod
    def _doubling_jumps(reach):
        """Return jump sizes expanding distance 1..reach in O(log reach) bit ops."""
        if reach <= 1:
            return ()
        jumps = []
        cov = 1
        while cov < reach:
            j = cov if cov <= reach - cov else (reach - cov)
            jumps.append(j)
            cov += j
        return tuple(jumps)

    def __init__(self, problem, deadline):
        self.capacity = problem.max_web_fluid
        rows, cols = problem._rows, problem._cols
        grid = problem._grid_h
        heights = sorted(set(grid) - {-1})
        # Move preparation compares height classes in pairs. Fall back on very
        # varied terrain, where the original fluid table needs no height masks.
        if len(heights) > 32:
            raise _TableBudgetReached
        codes = {h: i for i, h in enumerate(heights)}
        codes[-1] = 255
        packed = bytes(map(codes.__getitem__, grid))
        if cols > rows:
            # A fluid-limited neighborhood spans fewer bits with the short side first.
            packed = b''.join(packed[c::problem._stride] for c in range(cols))
            rows, cols = cols, rows
        self.stride = cols + 1
        self.size = rows * self.stride
        packed = packed[:self.size][::-1]
        by_height = {}
        digits = bytearray(b'0' * 256)
        for h in heights:
            digits[codes[h]] = ord('1')
            by_height[h] = int(packed.translate(digits), 2)
            digits[codes[h]] = ord('0')
        passable = sum(by_height.values())
        self.passable = passable
        lower = 0
        extremes = []
        for h, bits in sorted(by_height.items()):
            extremes.append((bits, lower, passable ^ (lower | bits)))
            lower |= bits

        # Precompute binary-doubling passability masks for O(log R) swing BFS.
        reach = min(problem.swing_range, self.capacity)
        r_h = min(reach, cols - 1)
        r_v = min(reach, rows - 1)
        self._has_h = r_h > 0
        self._has_v = r_v > 0

        def build_doubling(step, dim_reach):
            jumps = self._doubling_jumps(dim_reach)
            if not jumps:
                return ()
            needed = set(jumps)
            max_k = max(needed)
            cur_p = passable
            cur_n = passable
            mp = {1: passable}
            mn = {1: passable}
            for k in range(2, max_k + 1):
                cur_p = cur_p & (passable << ((k - 1) * step))
                cur_n = cur_n & (passable >> ((k - 1) * step))
                if k in needed:
                    mp[k] = cur_p
                    mn[k] = cur_n
            return tuple((j * step, None if j == 1 else mp[j], None if j == 1 else mn[j]) for j in jumps)

        self._dbl_h = build_doubling(1, r_h)
        self._dbl_v = build_doubling(self.stride, r_v)

        self.unit_p1 = 0
        self.unit_m1 = 0
        self.unit_ps = 0
        self.unit_ms = 0
        extra_moves = []
        for step, dim_size in ((1, cols), (self.stride, rows)):
            valid = passable
            for distance in range(1, min(problem.swing_range, self.capacity, dim_size - 1) + 1):
                if perf_counter() >= deadline:
                    raise _TableBudgetReached
                shift = distance * step
                valid &= passable << shift
                for positive, legal in ((True, valid), (False, valid >> shift)):
                    slide = int.__lshift__ if positive else int.__rshift__
                    if distance > 1:
                        # Split off a unit step if it preserves fluid cost. Only a
                        # peak or valley at the split can make the longer swing cheaper.
                        needed = 0
                        for middle, below, above in extremes:
                            needed |= slide(middle, step) & (
                                (below & slide(below, shift)) | (above & slide(above, shift)))
                        legal &= needed
                    if not legal:
                        continue
                    masks = {}
                    base = legal
                    for landing_h, landing in by_height.items():
                        destinations = slide(landing, shift) & legal
                        if destinations:
                            for source_h, sources in by_height.items():
                                if source_h < landing_h:
                                    climbed = destinations & sources
                                    if climbed:
                                        base ^= climbed
                                        cost = distance + landing_h - source_h
                                        masks[cost] = masks.get(cost, 0) | climbed
                    if base:
                        masks[distance] = base
                    for cost, mask in masks.items():
                        if cost > self.capacity:
                            continue
                        if cost == 1:
                            if step == 1:
                                if positive:
                                    self.unit_p1 |= mask
                                else:
                                    self.unit_m1 |= mask
                            else:
                                if positive:
                                    self.unit_ps |= mask
                                else:
                                    self.unit_ms |= mask
                        else:
                            extra_moves.append((cost, shift, positive, mask))
                if (len(extra_moves) + 4 + 2 * (len(self._dbl_h) + len(self._dbl_v))) * ((self.size + 7) // 8) > 32_000_000:
                    raise _TableBudgetReached
        extra_moves.sort()
        self.extra_moves = extra_moves
        trig = 0
        for _, shift, positive, mask in extra_moves:
            trig |= (mask >> shift) if positive else (mask << shift)
        self.extra_trigger = trig

    def distances(self, target, deadline):
        capacity = self.capacity
        stride = self.stride
        row = target // stride
        # Every tile on a feasible final leg lies within capacity steps of the target.
        start = max(0, row - capacity) * stride
        stop = min(self.size, (row + capacity + 1) * stride)
        window = (1 << (stop - start)) - 1

        m_p1 = (self.unit_p1 >> start) & window
        m_m1 = (self.unit_m1 >> start) & window
        m_ps = (self.unit_ps >> start) & window
        m_ms = (self.unit_ms >> start) & window

        local_trig = (self.extra_trigger >> start) & window
        if local_trig:
            extra_moves = [
                (cost, shift, positive, local)
                for cost, shift, positive, mask in self.extra_moves
                if (local := (mask >> start) & window)
            ]
        else:
            extra_moves = ()

        seed = 1 << (target - start)
        pending = [0] * (capacity + 1)
        pending[0] = seed
        fluid_layers = []
        reached = 0
        max_pending = 0

        if extra_moves:
            min_extra = extra_moves[0][0]
            for cost in range(capacity + 1):
                if cost > max_pending:
                    break
                if not (cost & 15) and perf_counter() >= deadline:
                    raise _TableBudgetReached
                front = pending[cost] & ~reached
                reached |= front
                fluid_layers.append(reached)
                if front:
                    if cost < capacity:
                        nxt = (
                            ((front << 1) & m_p1)
                            | ((front >> 1) & m_m1)
                            | ((front << stride) & m_ps)
                            | ((front >> stride) & m_ms)
                        )
                        if nxt:
                            pending[cost + 1] |= nxt
                            if cost + 1 > max_pending:
                                max_pending = cost + 1
                    if cost + min_extra <= capacity:
                        cfront = front & local_trig
                        if cfront:
                            for extra, shift, positive, mask in extra_moves:
                                nc = cost + extra
                                if nc > capacity:
                                    break
                                moved = (cfront << shift) if positive else (cfront >> shift)
                                hit = moved & mask
                                if hit:
                                    pending[nc] |= hit
                                    if nc > max_pending:
                                        max_pending = nc
        else:
            for cost in range(capacity + 1):
                if cost > max_pending:
                    break
                if not (cost & 15) and perf_counter() >= deadline:
                    raise _TableBudgetReached
                front = pending[cost] & ~reached
                reached |= front
                fluid_layers.append(reached)
                if front and cost < capacity:
                    nxt = (
                        ((front << 1) & m_p1)
                        | ((front >> 1) & m_m1)
                        | ((front << stride) & m_ps)
                        | ((front >> stride) & m_ms)
                    )
                    if nxt:
                        pending[cost + 1] |= nxt
                        max_pending = cost + 1

        # Tighten to the byte-aligned span of actually reached tiles before swing BFS & unpack.
        lo_shift = ((reached & -reached).bit_length() - 1) & ~7
        new_start = start + lo_shift
        if lo_shift:
            reached_t = reached >> lo_shift
            seed_t = seed >> lo_shift
        else:
            reached_t = reached
            seed_t = seed
        wbits = reached_t.bit_length()
        size = (wbits + 7) // 8

        # Both distances are optimistic. Swing paths may use any tile with a
        # feasible fluid route to the destination of this leg.
        seen = front = seed_t
        swing_layers = [seed_t]
        if seen != reached_t:
            win = (1 << wbits) - 1
            pl = (self.passable >> new_start) & win
            has_h = self._has_h
            has_v = self._has_v
            loc_h = tuple(
                (sh, pl if mp is None else ((mp >> new_start) & win), pl if mn is None else ((mn >> new_start) & win))
                for sh, mp, mn in self._dbl_h
            ) if has_h else ()
            loc_v = tuple(
                (sh, pl if mp is None else ((mp >> new_start) & win), pl if mn is None else ((mn >> new_start) & win))
                for sh, mp, mn in self._dbl_v
            ) if has_v else ()
            while seen != reached_t:
                following = 0
                if has_h:
                    xr = (front << 1) & pl
                    xl = (front >> 1) & pl
                    for sh, mp, mn in loc_h:
                        xr |= (xr << sh) & mp
                        xl |= (xl >> sh) & mn
                    following = xr | xl
                if has_v:
                    xd = (front << stride) & pl
                    xu = (front >> stride) & pl
                    for sh, mp, mn in loc_v:
                        xd |= (xd << sh) & mp
                        xu |= (xu >> sh) & mn
                    following |= xd | xu
                front = following & reached_t & ~seen
                seen |= front
                assert front, "A fluid-reachable tile must also be reachable by swings"
                swing_layers.append(seen)
                if not (len(swing_layers) & 15) and perf_counter() >= deadline:
                    raise _TableBudgetReached

        lane_mask = int.from_bytes(b'\x01' * size, 'little')
        return (
            new_start,
            self._unpack(fluid_layers, size, lane_mask, lo_shift),
            self._unpack(swing_layers, size, lane_mask, 0),
        )

    @staticmethod
    def _unpack(layers, size, lane_mask, lo_shift=0):
        """Store distance + 1 per byte; zero means unreachable."""
        last = len(layers)
        planes = []
        for digit in range(last.bit_length()):
            period = 1 << digit
            plane = layers[-1] if (last & period) else 0
            # Each multiple of the period toggles this bit. A prefix mask
            # before that boundary toggles every earlier tile in one operation.
            for i in range(period if digit else 2, last + 1, period):
                plane ^= layers[i - 2]
            if lo_shift:
                plane >>= lo_shift
            planes.append(plane)
        result = bytearray(8 * size)
        for lane in range(8):
            values = 0
            for digit, plane in enumerate(planes):
                values |= ((plane >> lane) & lane_mask) << digit
            result[lane::8] = values.to_bytes(size, 'little')
        return result


class _CachePlanner:
    """Lower bound over consecutive refills, including each cache's reuse delay."""

    def __init__(self, problem, deadline):
        capacity = self.capacity = problem.max_web_fluid
        sites = [*problem._caches_by_cell, problem._dest_cell]
        self.info = list(problem._caches_by_cell.values())
        self.goal = len(self.info)
        self.links_by_cell = {}
        terrain = _Terrain(problem, deadline)
        self.original_stride = problem._stride
        self.transposed_stride = terrain.stride if problem._cols > problem._rows else 0
        t_stride = terrain.stride
        t_rows = terrain.size // t_stride
        self.distances = []
        for cell in sites:
            if perf_counter() >= deadline:
                raise _TableBudgetReached
            self.distances.append(terrain.distances(self.index(cell), deadline))
        self._t_stride = t_stride

        # tail[i][f] is the remaining time immediately after refilling cache i with f fluid.
        self.tail = [[math.inf] * (capacity + 1) for _ in self.info]
        incoming = [[] for _ in self.info]
        queue = []
        for i, cell in enumerate(sites[:-1]):
            for j, spend, turns in self.links(cell):
                if j == self.goal:
                    heapq.heappush(queue, (turns + 1, spend, i))
                else:
                    delay = self.info[i][2] if i == j else 0
                    incoming[j].append((i, spend, max(delay, turns) + 1))
        lowest = [capacity + 1] * self.goal
        while queue:
            turns, required, j = heapq.heappop(queue)
            if required >= lowest[j]:
                continue
            if perf_counter() >= deadline:
                raise _TableBudgetReached
            self.tail[j][required:lowest[j]] = [turns] * (lowest[j] - required)
            lowest[j] = required
            before_refill = max(0, required - self.info[j][1])
            for i, spend, duration in incoming[j]:
                need = spend + before_refill
                if need < lowest[i]:
                    heapq.heappush(queue, (turns + duration, need, i))

        # Pre-bind live cache metadata per terrain row for fast O(nearby_caches) queries.
        goal_start, goal_ground, goal_swings = self.distances[self.goal]
        self._goal_start = goal_start
        self._goal_len = len(goal_ground)
        self._goal_ground = goal_ground
        self._goal_swings = goal_swings
        query_by_row = [[] for _ in range(t_rows)]
        for j in range(self.goal):
            if lowest[j] > capacity:
                continue
            start, ground, swings = self.distances[j]
            g_len = len(ground)
            if not g_len:
                continue
            r_lo = start // t_stride
            r_hi = (start + g_len - 1) // t_stride
            if r_hi >= t_rows:
                r_hi = t_rows - 1
            entry = (j, start, g_len, ground, swings, self.info[j][1], self.tail[j])
            for r in range(r_lo, r_hi + 1):
                query_by_row[r].append(entry)
        self._query_by_row = query_by_row
        self._cell_options = [None] * len(problem._grid_h)

    def index(self, cell):
        if self.transposed_stride:
            row, col = divmod(cell, self.original_stride)
            return col * self.transposed_stride + row
        return cell

    def links(self, cell):
        options = self.links_by_cell.get(cell)
        if options is None:
            options = []
            index = self.index(cell)
            for j, (start, ground, swings) in enumerate(self.distances):
                pos = index - start
                if 0 <= pos < len(ground) and ground[pos]:
                    options.append((j, ground[pos] - 1, swings[pos] - 1))
            self.links_by_cell[cell] = options
        return options

    def estimate(self, cell, fluid, cooldowns):
        cell_options = self._cell_options
        cached = cell_options[cell]
        if cached is None:
            if self.transposed_stride:
                row, col = divmod(cell, self.original_stride)
                index = col * self.transposed_stride + row
                t_row = col
            else:
                index = cell
                t_row = cell // self._t_stride
            g_pos = index - self._goal_start
            if 0 <= g_pos < self._goal_len and self._goal_ground[g_pos]:
                goal_spend = self._goal_ground[g_pos] - 1
                goal_turns = self._goal_swings[g_pos]
            else:
                goal_spend = self.capacity + 1
                goal_turns = math.inf
            c_links = []
            for j, start, g_len, ground, swings, refill, tail_j in self._query_by_row[t_row]:
                pos = index - start
                if 0 <= pos < g_len and ground[pos]:
                    c_links.append((ground[pos] - 1, j, swings[pos], refill, tail_j))
            if len(c_links) > 1:
                c_links.sort()
            cached = (goal_spend, goal_turns, tuple(c_links))
            cell_options[cell] = cached

        goal_spend, goal_turns, c_links = cached
        best = goal_turns if goal_spend <= fluid else math.inf
        cap = self.capacity
        if not cooldowns:
            for spend, _, travel_p1, refill, tail_j in c_links:
                if spend > fluid:
                    break
                post = fluid - spend + refill
                if post > cap:
                    post = cap
                cand = travel_p1 + tail_j[post]
                if cand < best:
                    best = cand
        elif len(cooldowns) == 1:
            cd_i, cd_rem = cooldowns[0]
            cd_p1 = cd_rem + 1
            for spend, j, travel_p1, refill, tail_j in c_links:
                if spend > fluid:
                    break
                post = fluid - spend + refill
                if post > cap:
                    post = cap
                t = cd_p1 if (j == cd_i and cd_p1 > travel_p1) else travel_p1
                cand = t + tail_j[post]
                if cand < best:
                    best = cand
        else:
            for spend, j, travel_p1, refill, tail_j in c_links:
                if spend > fluid:
                    break
                post = fluid - spend + refill
                if post > cap:
                    post = cap
                t = travel_p1
                for ci, rem in cooldowns:
                    if ci == j:
                        if rem + 1 > t:
                            t = rem + 1
                        break
                cand = t + tail_j[post]
                if cand < best:
                    best = cand
        return best


class _FluidTable:
    """Minimum fluid needed to arrive within each turn count, remembering one cache."""

    def __init__(self, problem, deadline, track_cooldowns=True):
        stride = problem._stride
        num_free = problem._rows * stride
        self._stride = stride
        self._grid_h = problem._grid_h
        self._num_free = num_free

        reach = problem.swing_range
        capacity = problem.max_web_fluid
        reach_h = min(reach, problem._cols - 1, capacity)
        reach_v = min(reach, problem._rows - 1, capacity)
        self._tail_r = tuple((d, d) for d in range(2, reach_h + 1))
        self._tail_l = tuple((-d, d) for d in range(2, reach_h + 1))
        self._tail_d = tuple((d * stride, d) for d in range(2, reach_v + 1))
        self._tail_u = tuple((-d * stride, d) for d in range(2, reach_v + 1))
        self._has_swings = reach > 0 and capacity > 0

        self.variants = [None] * num_free
        self._stationary_dmg, self._incoming_extra, self._refill_items = self._build_extra_edges(
            problem, deadline, track_cooldowns
        )
        num_states = len(self._incoming_extra)
        goal = problem._dest_cell
        self._capacity = capacity
        self._best_needed = [capacity + 1] * num_states
        self._best_needed[goal] = 0
        self.labels = [[] for _ in range(num_states)]
        self.labels[goal].append((0, 0))
        self._layer = {goal: 0}
        self._label_count = 1
        self._turns = 0
        self._budget_remaining = deadline - perf_counter()
        if self._budget_remaining <= 0:
            raise _TableBudgetReached

    @staticmethod
    def _check_time(deadline):
        if perf_counter() >= deadline:
            raise _TableBudgetReached

    def _build_extra_edges(self, problem, deadline, track_cooldowns=True):
        self._check_time(deadline)
        stride = self._stride
        grid_h = self._grid_h
        num_free = self._num_free
        dest_id = problem._dest_cell
        capacity = problem.max_web_fluid
        reach = problem.swing_range
        villain_dmg = problem.villain_damage

        dmg_by_state = None
        for cycle in problem.villain_cycles.values():
            tile = cycle[0]
            if all(position == tile for position in cycle):
                if dmg_by_state is None:
                    dmg_by_state = [0] * num_free
                dmg_by_state[tile[0] * stride + tile[1]] += villain_dmg

        incoming_extra = [None] * num_free
        refills = {}
        web_caches = problem.web_caches

        if not track_cooldowns:
            for (r, c), (_, amount, _) in web_caches.items():
                cell = r * stride + c
                if grid_h[cell] < 0 or cell == dest_id:
                    continue
                dmg = dmg_by_state[cell] if dmg_by_state is not None else 0
                bucket = refills.get(cell)
                if bucket is None:
                    refills[cell] = [(cell, dmg, amount)]
                else:
                    bucket.append((cell, dmg, amount))
            return dmg_by_state, incoming_extra, tuple(refills.items())

        variants = self.variants
        timer_states = []
        edge_count = 0

        def get_variant(target_cell, tr, tc, cache_cell, cache_r, cache_c, cache_index, rem):
            by_tile = variants[target_cell]
            if by_tile is None:
                timers = {}
                variants[target_cell] = {cache_index: timers}
            else:
                timers = by_tile.get(cache_index)
                if timers is None:
                    timers = {}
                    by_tile[cache_index] = timers
                else:
                    sid = timers.get(rem)
                    if sid is not None:
                        return sid
            sid = len(incoming_extra)
            timers[rem] = sid
            timer_states.append((sid, target_cell, tr, tc, cache_cell, cache_r, cache_c, cache_index, rem))
            incoming_extra.append([])
            if dmg_by_state is not None:
                dmg_by_state.append(dmg_by_state[target_cell])
            return sid

        def add_extra(dest, src, cost):
            bucket = incoming_extra[dest]
            if bucket is None:
                incoming_extra[dest] = [(src, cost)]
            else:
                bucket.append((src, cost))

        caches_by_cell = {}
        for (r, c), info in web_caches.items():
            cell = r * stride + c
            if grid_h[cell] < 0 or cell == dest_id:
                continue
            caches_by_cell[cell] = info
            cache_index, amount, cooldown = info
            dmg = dmg_by_state[cell] if dmg_by_state is not None else 0
            if cooldown > 0:
                dest = get_variant(cell, r, c, cell, r, c, cache_index, cooldown)
            else:
                dest = cell
            bucket = refills.get(dest)
            if bucket is None:
                refills[dest] = [(cell, dmg, amount)]
            else:
                bucket.append((cell, dmg, amount))
            edge_count += 1

        # Expand discovered cooldown timer states only; free-to-free swings use ray-cutoff on grid_h.
        cached_swings = {}
        dirs = ((-1, 0, -stride), (1, 0, stride), (0, -1, -1), (0, 1, 1))
        for idx, (sid, cell, r, c, cache_cell, cache_r, cache_c, cache_index, remaining) in enumerate(timer_states):
            if not (idx & 4095) and perf_counter() >= deadline:
                raise _TableBudgetReached
            swings = cached_swings.get(cell)
            if swings is None:
                h0 = grid_h[cell]
                swings = []
                for dr, dc, step in dirs:
                    pos = cell
                    for d in range(1, reach + 1):
                        pos += step
                        hs = grid_h[pos]
                        if hs < 0:
                            break
                        cost = d + (hs - h0 if hs > h0 else 0)
                        if cost <= capacity:
                            swings.append((pos, r + dr * d, c + dc * d, cost))
                cached_swings[cell] = swings

            if remaining == 1:
                for target_cell, _, _, cost in swings:
                    add_extra(target_cell, sid, cost)
                add_extra(cell, sid, 0)
            elif remaining == 2:
                for target_cell, tr, tc, cost in swings:
                    if target_cell == cache_cell:
                        dest = get_variant(target_cell, tr, tc, cache_cell, cache_r, cache_c, cache_index, 1)
                    else:
                        dest = target_cell
                    add_extra(dest, sid, cost)
                wait_dest = (
                    get_variant(cell, r, c, cache_cell, cache_r, cache_c, cache_index, 1)
                    if cell == cache_cell
                    else cell
                )
                add_extra(wait_dest, sid, 0)
            else:
                next_rem = remaining - 1
                for target_cell, tr, tc, cost in swings:
                    if target_cell == dest_id:
                        dest = target_cell
                    elif target_cell == cache_cell:
                        dest = get_variant(target_cell, tr, tc, cache_cell, cache_r, cache_c, cache_index, next_rem)
                    elif (
                        (tr == cache_r and -reach <= tc - cache_c <= reach)
                        or (tc == cache_c and -reach <= tr - cache_r <= reach)
                    ):
                        dest = get_variant(target_cell, tr, tc, cache_cell, cache_r, cache_c, cache_index, next_rem)
                    else:
                        dest = target_cell
                    add_extra(dest, sid, cost)

                wait_dest = get_variant(cell, r, c, cache_cell, cache_r, cache_c, cache_index, next_rem)
                incoming_extra[wait_dest].append((sid, 0))

            edge_count += len(swings) + 1
            cache = caches_by_cell.get(cell)
            if cache is not None and cell != cache_cell:
                new_index, amount, cooldown = cache
                dmg = dmg_by_state[cell] if dmg_by_state is not None else 0
                if cooldown > 0:
                    dest = get_variant(cell, r, c, cell, r, c, new_index, cooldown)
                else:
                    dest = cell
                bucket = refills.get(dest)
                if bucket is None:
                    refills[dest] = [(sid, dmg, amount)]
                else:
                    bucket.append((sid, dmg, amount))
                edge_count += 1
            if edge_count >= 1_000_000:
                raise _TableBudgetReached

        return dmg_by_state, incoming_extra, tuple(refills.items())

    def _advance(self, deadline):
        # Expand one backward turn layer using exact ray-cutoff on free tiles.
        if perf_counter() >= deadline:
            raise _TableBudgetReached
        grid_h = self._grid_h
        stride = self._stride
        num_free = self._num_free
        incoming_extra = self._incoming_extra
        dmg_by_state = self._stationary_dmg
        best_needed = self._best_needed
        capacity = self._capacity
        label_count = self._label_count
        layer = self._layer
        following = {}

        if dmg_by_state is None:
            tail_r = self._tail_r
            tail_l = self._tail_l
            tail_d = self._tail_d
            tail_u = self._tail_u
            has_swings = self._has_swings
            for target, needed in layer.items():
                if target < num_free and has_swings and needed < capacity:
                    ht = grid_h[target]
                    n1 = needed + 1
                    # Right (+1)
                    pos = target + 1
                    hs = grid_h[pos]
                    if hs >= 0:
                        bn = best_needed[pos]
                        if hs == ht:
                            if n1 < bn:
                                best_needed[pos] = n1
                                following[pos] = n1
                                go = True
                            else:
                                go = pos in following
                        elif hs < ht:
                            req = n1 + ht - hs
                            if req < bn:
                                best_needed[pos] = req
                                following[pos] = req
                                go = True
                            else:
                                go = not (bn <= n1 and pos not in following)
                        else:
                            if n1 < bn:
                                best_needed[pos] = n1
                                following[pos] = n1
                                go = True
                            else:
                                go = not (bn + hs - ht <= n1 and pos not in following)
                        if go:
                            for off, d in tail_r:
                                pos = target + off
                                hs = grid_h[pos]
                                if hs < 0:
                                    break
                                nd = needed + d
                                bn = best_needed[pos]
                                if hs == ht:
                                    if nd < bn:
                                        best_needed[pos] = nd
                                        following[pos] = nd
                                    elif pos not in following:
                                        break
                                elif hs < ht:
                                    req = nd + ht - hs
                                    if req < bn:
                                        best_needed[pos] = req
                                        following[pos] = req
                                    elif bn <= nd and pos not in following:
                                        break
                                else:
                                    if nd < bn:
                                        best_needed[pos] = nd
                                        following[pos] = nd
                                    elif bn + hs - ht <= nd and pos not in following:
                                        break
                    # Left (-1)
                    pos = target - 1
                    hs = grid_h[pos]
                    if hs >= 0:
                        bn = best_needed[pos]
                        if hs == ht:
                            if n1 < bn:
                                best_needed[pos] = n1
                                following[pos] = n1
                                go = True
                            else:
                                go = pos in following
                        elif hs < ht:
                            req = n1 + ht - hs
                            if req < bn:
                                best_needed[pos] = req
                                following[pos] = req
                                go = True
                            else:
                                go = not (bn <= n1 and pos not in following)
                        else:
                            if n1 < bn:
                                best_needed[pos] = n1
                                following[pos] = n1
                                go = True
                            else:
                                go = not (bn + hs - ht <= n1 and pos not in following)
                        if go:
                            for off, d in tail_l:
                                pos = target + off
                                hs = grid_h[pos]
                                if hs < 0:
                                    break
                                nd = needed + d
                                bn = best_needed[pos]
                                if hs == ht:
                                    if nd < bn:
                                        best_needed[pos] = nd
                                        following[pos] = nd
                                    elif pos not in following:
                                        break
                                elif hs < ht:
                                    req = nd + ht - hs
                                    if req < bn:
                                        best_needed[pos] = req
                                        following[pos] = req
                                    elif bn <= nd and pos not in following:
                                        break
                                else:
                                    if nd < bn:
                                        best_needed[pos] = nd
                                        following[pos] = nd
                                    elif bn + hs - ht <= nd and pos not in following:
                                        break
                    # Down (+stride)
                    pos = target + stride
                    hs = grid_h[pos]
                    if hs >= 0:
                        bn = best_needed[pos]
                        if hs == ht:
                            if n1 < bn:
                                best_needed[pos] = n1
                                following[pos] = n1
                                go = True
                            else:
                                go = pos in following
                        elif hs < ht:
                            req = n1 + ht - hs
                            if req < bn:
                                best_needed[pos] = req
                                following[pos] = req
                                go = True
                            else:
                                go = not (bn <= n1 and pos not in following)
                        else:
                            if n1 < bn:
                                best_needed[pos] = n1
                                following[pos] = n1
                                go = True
                            else:
                                go = not (bn + hs - ht <= n1 and pos not in following)
                        if go:
                            for off, d in tail_d:
                                pos = target + off
                                hs = grid_h[pos]
                                if hs < 0:
                                    break
                                nd = needed + d
                                bn = best_needed[pos]
                                if hs == ht:
                                    if nd < bn:
                                        best_needed[pos] = nd
                                        following[pos] = nd
                                    elif pos not in following:
                                        break
                                elif hs < ht:
                                    req = nd + ht - hs
                                    if req < bn:
                                        best_needed[pos] = req
                                        following[pos] = req
                                    elif bn <= nd and pos not in following:
                                        break
                                else:
                                    if nd < bn:
                                        best_needed[pos] = nd
                                        following[pos] = nd
                                    elif bn + hs - ht <= nd and pos not in following:
                                        break
                    # Up (-stride)
                    pos = target - stride
                    hs = grid_h[pos]
                    if hs >= 0:
                        bn = best_needed[pos]
                        if hs == ht:
                            if n1 < bn:
                                best_needed[pos] = n1
                                following[pos] = n1
                                go = True
                            else:
                                go = pos in following
                        elif hs < ht:
                            req = n1 + ht - hs
                            if req < bn:
                                best_needed[pos] = req
                                following[pos] = req
                                go = True
                            else:
                                go = not (bn <= n1 and pos not in following)
                        else:
                            if n1 < bn:
                                best_needed[pos] = n1
                                following[pos] = n1
                                go = True
                            else:
                                go = not (bn + hs - ht <= n1 and pos not in following)
                        if go:
                            for off, d in tail_u:
                                pos = target + off
                                hs = grid_h[pos]
                                if hs < 0:
                                    break
                                nd = needed + d
                                bn = best_needed[pos]
                                if hs == ht:
                                    if nd < bn:
                                        best_needed[pos] = nd
                                        following[pos] = nd
                                    elif pos not in following:
                                        break
                                elif hs < ht:
                                    req = nd + ht - hs
                                    if req < bn:
                                        best_needed[pos] = req
                                        following[pos] = req
                                    elif bn <= nd and pos not in following:
                                        break
                                else:
                                    if nd < bn:
                                        best_needed[pos] = nd
                                        following[pos] = nd
                                    elif bn + hs - ht <= nd and pos not in following:
                                        break
                extra = incoming_extra[target]
                if extra is not None:
                    for source, spend in extra:
                        required = needed + spend
                        if required < best_needed[source]:
                            best_needed[source] = required
                            following[source] = required
        else:
            dir_rays = (
                ((1, 1),) + self._tail_r,
                ((-1, 1),) + self._tail_l,
                ((stride, 1),) + self._tail_d,
                ((-stride, 1),) + self._tail_u,
            )
            has_swings = self._has_swings
            for target, needed in layer.items():
                base = needed + dmg_by_state[target]
                if base <= capacity:
                    if target < num_free and has_swings and base < capacity:
                        ht = grid_h[target]
                        for ray in dir_rays:
                            for off, d in ray:
                                pos = target + off
                                hs = grid_h[pos]
                                if hs < 0:
                                    break
                                nd = base + d
                                bn = best_needed[pos]
                                if hs == ht:
                                    if nd < bn:
                                        best_needed[pos] = nd
                                        following[pos] = nd
                                    elif dmg_by_state[pos] == 0 and pos not in following:
                                        break
                                elif hs < ht:
                                    req = nd + ht - hs
                                    if req < bn:
                                        best_needed[pos] = req
                                        following[pos] = req
                                    elif bn <= nd and dmg_by_state[pos] == 0 and pos not in following:
                                        break
                                else:
                                    if nd < bn:
                                        best_needed[pos] = nd
                                        following[pos] = nd
                                    elif bn + hs - ht <= nd and dmg_by_state[pos] == 0 and pos not in following:
                                        break
                    extra = incoming_extra[target]
                    if extra is not None:
                        for source, spend in extra:
                            required = base + spend
                            if required < best_needed[source]:
                                best_needed[source] = required
                                following[source] = required

        layer_get = layer.get
        for rtarget, refill_edges in self._refill_items:
            needed = layer_get(rtarget)
            if needed is not None:
                for source, spend, refill in refill_edges:
                    # For a refill the tank cap applies before end-of-turn damage.
                    before_spending = needed + spend
                    if before_spending <= capacity:
                        required = before_spending - refill
                        if required < 0:
                            required = 0
                        if required < best_needed[source]:
                            best_needed[source] = required
                            following[source] = required

        if label_count + len(following) >= 500_000:
            raise _TableBudgetReached
        self._turns += 1
        turns = self._turns
        labels = self.labels
        for source, required in following.items():
            labels[source].append((-required, turns))
        self._label_count = label_count + len(following)
        self._layer = following
        if not following:
            self._incoming_extra = None
            self._refill_items = ()

    def _first_affordable(self, state_id, fluid):
        # Negative fluid requirements increase with turns, allowing binary search.
        best_needed = self._best_needed
        if self._layer and best_needed[state_id] > fluid:
            t0 = perf_counter()
            deadline = t0 + self._budget_remaining
            try:
                while self._layer and best_needed[state_id] > fluid:
                    self._advance(deadline)
            finally:
                self._budget_remaining -= perf_counter() - t0
        if best_needed[state_id] > fluid:
            return math.inf
        labels = self.labels[state_id]
        index = bisect_left(labels, (-fluid,))
        return labels[index][1] if index < len(labels) else math.inf

    def travel_turns_cell(self, cell, fluid, active_cd):
        """Exact relaxed travel turns from flat cell ID and sparse active cooldowns."""
        estimate = self._first_affordable(cell, fluid)
        if estimate == math.inf:
            return math.inf
        if active_cd:
            by_tile = self.variants[cell]
            if by_tile is not None:
                for cache_index, rem in active_cd:
                    timers = by_tile.get(cache_index)
                    if timers is not None:
                        state_id = timers.get(rem)
                        if state_id is not None:
                            alt = self._first_affordable(state_id, fluid)
                            if alt > estimate:
                                estimate = alt
                                if estimate == math.inf:
                                    return math.inf
        return estimate

    def travel_turns(self, tile, fluid, cooldowns):
        cell = tile[0] * self._stride + tile[1]
        estimate = self._first_affordable(cell, fluid)
        if estimate == math.inf:
            return math.inf
        by_tile = self.variants[cell]
        if by_tile is not None:
            for cache_index, timers in by_tile.items():
                state_id = timers.get(cooldowns[cache_index])
                if state_id is not None:
                    alt = self._first_affordable(state_id, fluid)
                    if alt > estimate:
                        estimate = alt
                        if estimate == math.inf:
                            return math.inf
        return estimate


def create_spiderman_problem(game):
    return SpiderManProblem(game)


def _astar_spiderman(problem):
    """Fast specialized A* for SpiderManProblem with fluid dominance, sparse cooldowns,
    flat cell IDs, deferred DP advances, and lazy search.Node path reconstruction."""
    stride = problem._stride
    dest_cell = problem._dest_cell
    start_loc, start_fluid, _, _, _ = problem.initial
    start_cell = start_loc[0] * stride + start_loc[1]

    h_root = problem._exact_h_cell(start_cell, start_fluid, ())
    if h_root == math.inf:
        return None

    # back[nid] = (parent_nid, action_code): >=0 swing target_cell, -1 wait, -2 refill
    back = [(-1, -1)]
    open_heap = [(h_root, h_root, -start_fluid, 0, start_cell, 0, (), True)]
    dom = {(start_cell, 0, ()): (0, start_fluid)}
    dom_get = dom.get

    heappop = heapq.heappop
    heappush = heapq.heappush
    patrol_period = problem.patrol_period
    has_villains = bool(problem._villain_cell_cycles)
    max_web_fluid = problem.max_web_fluid
    caches_by_cell = problem._caches_by_cell
    cell_swings = problem._cell_swings
    villain_dmg_at = problem._villain_damage_cell_at_phase
    cache_est = problem._cache_estimate
    _bisect_left = bisect_left
    _inf = math.inf
    _tuple = tuple

    def push_candidate(ncell, nfluid, nphase, ncd, g_prime, parent_nid, action_code, table, best_needed, labels, variants):
        dom_key = (ncell, nphase, ncd)
        entry = dom_get(dom_key)
        if entry is None:
            dom[dom_key] = (g_prime, nfluid)
        elif type(entry) is _tuple:
            eg, ef = entry
            if eg <= g_prime and ef >= nfluid:
                return
            if g_prime <= eg and nfluid >= ef:
                dom[dom_key] = (g_prime, nfluid)
            else:
                dom[dom_key] = [(eg, ef), (g_prime, nfluid)]
        else:
            for eg, ef in entry:
                if eg <= g_prime and ef >= nfluid:
                    return
            new_entry = [pair for pair in entry if not (g_prime <= pair[0] and nfluid >= pair[1])]
            new_entry.append((g_prime, nfluid))
            dom[dom_key] = new_entry[0] if len(new_entry) == 1 else new_entry

        if ncell == dest_cell:
            h_val = 1
            child_exact = True
        elif cache_est is not None:
            h_val = cache_est(ncell, nfluid, ncd)
            if h_val == _inf:
                return
            child_exact = True
        elif table is not None:
            if best_needed[ncell] > nfluid:
                if not table._layer:
                    return
                h_val = table._turns + 2
                child_exact = False
            else:
                neg_nf = -nfluid
                lbls = labels[ncell]
                if lbls[0][0] >= neg_nf:
                    est = lbls[0][1]
                else:
                    idx = _bisect_left(lbls, (neg_nf,))
                    est = lbls[idx][1] if idx < len(lbls) else _inf
                if est == _inf:
                    return
                child_exact = True
                if ncd:
                    by_tile = variants[ncell]
                    if by_tile is not None:
                        for ci, rem in ncd:
                            timers = by_tile.get(ci)
                            if timers is not None:
                                sid = timers.get(rem)
                                if sid is not None:
                                    if best_needed[sid] > nfluid:
                                        if not table._layer:
                                            return
                                        est = table._turns + 1
                                        child_exact = False
                                        break
                                    vl = labels[sid]
                                    if vl[0][0] >= neg_nf:
                                        alt = vl[0][1]
                                    else:
                                        vi = _bisect_left(vl, (neg_nf,))
                                        alt = vl[vi][1] if vi < len(vl) else _inf
                                    if alt > est:
                                        est = alt
                                        if est == _inf:
                                            return
                h_val = est + 1
        else:
            h_val = problem._exact_h_cell(ncell, nfluid, ncd)
            if h_val == _inf:
                return
            child_exact = True

        nid = len(back)
        back.append((parent_nid, action_code))
        heappush(open_heap, (g_prime + h_val, h_val, -nfluid, nid, ncell, nphase, ncd, child_exact))

    while open_heap:
        f_val, h_val, neg_fl, nid, cell, phase, active_cd, is_exact = heappop(open_heap)
        fluid = -neg_fl
        g = f_val - h_val

        entry = dom[(cell, phase, active_cd)]
        if type(entry) is _tuple:
            eg, ef = entry
            if eg <= g and ef >= fluid and (eg < g or ef > fluid):
                continue
        else:
            stale = False
            for eg, ef in entry:
                if eg <= g and ef >= fluid and (eg < g or ef > fluid):
                    stale = True
                    break
            if stale:
                continue

        if not is_exact:
            h_new = problem._exact_h_cell(cell, fluid, active_cd)
            if h_new == _inf:
                continue
            if h_new > h_val:
                heappush(open_heap, (g + h_new, h_new, neg_fl, nid, cell, phase, active_cd, True))
                continue

        if cell == dest_cell:
            # Reconstruct search.Node chain along the winning path without re-simulating villains.
            rev_actions = [("finish",)]
            cur = nid
            while cur > 0:
                prev, code = back[cur]
                if code >= 0:
                    rev_actions.append(("swing", (code // stride, code % stride)))
                elif code == -1:
                    rev_actions.append(("wait",))
                else:
                    rev_actions.append(("refill",))
                cur = prev
            rev_actions.reverse()
            dense_cd = [0] * len(problem.web_caches)
            for ci, rem in active_cd:
                dense_cd[ci] = rem
            goal_state = (problem.destination, fluid, phase, tuple(dense_cd), True)
            node = search.Node(problem.initial)
            last_idx = len(rev_actions) - 1
            for idx, act in enumerate(rev_actions):
                node = search.Node(goal_state if idx == last_idx else None, node, act, idx + 1)
            return node

        g_prime = g + 1
        next_phase = (phase + 1) % patrol_period if patrol_period > 1 else 0
        if active_cd:
            if len(active_cd) == 1:
                ci0, rem0 = active_cd[0]
                dec_cd = ((ci0, rem0 - 1),) if rem0 > 1 else ()
            else:
                dec_cd = tuple((ci, rem - 1) for ci, rem in active_cd if rem > 1)
        else:
            dec_cd = ()

        table = problem._fluid_table
        if table is not None:
            best_needed = table._best_needed
            labels = table.labels
            variants = table.variants
        else:
            best_needed = labels = variants = None

        dmg_get = villain_dmg_at(next_phase).get if has_villains else None
        for target_cell, cost in cell_swings(cell):
            next_fluid = fluid - cost - dmg_get(target_cell, 0) if dmg_get is not None else fluid - cost
            if next_fluid < 0:
                continue
            dom_key = (target_cell, next_phase, dec_cd)
            entry = dom_get(dom_key)
            if entry is None:
                dom[dom_key] = (g_prime, next_fluid)
            elif type(entry) is _tuple:
                eg, ef = entry
                if eg <= g_prime and ef >= next_fluid:
                    continue
                if g_prime <= eg and next_fluid >= ef:
                    dom[dom_key] = (g_prime, next_fluid)
                else:
                    dom[dom_key] = [(eg, ef), (g_prime, next_fluid)]
            else:
                dominated = False
                for eg, ef in entry:
                    if eg <= g_prime and ef >= next_fluid:
                        dominated = True
                        break
                if dominated:
                    continue
                new_entry = [pair for pair in entry if not (g_prime <= pair[0] and next_fluid >= pair[1])]
                new_entry.append((g_prime, next_fluid))
                dom[dom_key] = new_entry[0] if len(new_entry) == 1 else new_entry

            if target_cell == dest_cell:
                h_child = 1
                child_exact = True
            elif cache_est is not None:
                h_child = cache_est(target_cell, next_fluid, dec_cd)
                if h_child == _inf:
                    continue
                child_exact = True
            elif table is not None:
                if best_needed[target_cell] > next_fluid:
                    if not table._layer:
                        continue
                    h_child = table._turns + 2
                    child_exact = False
                else:
                    neg_nf = -next_fluid
                    lbls = labels[target_cell]
                    if lbls[0][0] >= neg_nf:
                        est = lbls[0][1]
                    else:
                        idx = _bisect_left(lbls, (neg_nf,))
                        est = lbls[idx][1] if idx < len(lbls) else _inf
                    if est == _inf:
                        continue
                    child_exact = True
                    if dec_cd:
                        by_tile = variants[target_cell]
                        if by_tile is not None:
                            for ci, rem in dec_cd:
                                timers = by_tile.get(ci)
                                if timers is not None:
                                    sid = timers.get(rem)
                                    if sid is not None:
                                        if best_needed[sid] > next_fluid:
                                            if not table._layer:
                                                est = _inf
                                                break
                                            est = table._turns + 1
                                            child_exact = False
                                            break
                                        vl = labels[sid]
                                        if vl[0][0] >= neg_nf:
                                            alt = vl[0][1]
                                        else:
                                            vi = _bisect_left(vl, (neg_nf,))
                                            alt = vl[vi][1] if vi < len(vl) else _inf
                                        if alt > est:
                                            est = alt
                                            if est == _inf:
                                                break
                            if est == _inf:
                                continue
                    h_child = est + 1
            else:
                h_child = problem._exact_h_cell(target_cell, next_fluid, dec_cd)
                if h_child == _inf:
                    continue
                child_exact = True

            child_nid = len(back)
            back.append((nid, target_cell))
            heappush(open_heap, (g_prime + h_child, h_child, -next_fluid, child_nid, target_cell, next_phase, dec_cd, child_exact))

        loc_dmg = dmg_get(cell, 0) if dmg_get is not None else 0

        if patrol_period > 1 or active_cd:
            wait_fluid = fluid - loc_dmg
            if wait_fluid >= 0:
                push_candidate(
                    cell, wait_fluid, next_phase, dec_cd,
                    g_prime, nid, -1, table, best_needed, labels, variants,
                )

        if fluid < max_web_fluid:
            cache = caches_by_cell.get(cell)
            if cache is not None:
                cidx, amount, cooldown = cache
                if not active_cd or (len(active_cd) == 1 and active_cd[0][0] != cidx) or all(ci != cidx for ci, _ in active_cd):
                    refill_fluid = (fluid + amount if fluid + amount < max_web_fluid else max_web_fluid) - loc_dmg
                    if refill_fluid >= 0:
                        if cooldown == 0:
                            refill_cd = dec_cd
                        elif not dec_cd:
                            refill_cd = ((cidx, cooldown),)
                        elif len(dec_cd) == 1:
                            refill_cd = (
                                ((cidx, cooldown), dec_cd[0])
                                if cidx < dec_cd[0][0]
                                else (dec_cd[0], (cidx, cooldown))
                            )
                        else:
                            refill_cd = tuple(sorted(dec_cd + ((cidx, cooldown),)))
                        push_candidate(
                            cell, refill_fluid, next_phase, refill_cd,
                            g_prime, nid, -2, table, best_needed, labels, variants,
                        )

    return None


def astar_search(problem, heuristic):
    """Return the goal node if found, None otherwise."""
    is_spiderman = type(problem) is SpiderManProblem
    if (
        is_spiderman
        and getattr(heuristic, "__self__", None) is problem
        and getattr(heuristic, "__func__", None) is SpiderManProblem.h
    ):
        return _astar_spiderman(problem)

    # Generic fallback for custom heuristics or non-SpiderMan Problem subclasses.
    counter = itertools.count()
    root = search.Node(problem.initial)
    h_root = heuristic(root)
    if h_root == math.inf:
        return None
    root_tie = -root.state[1] if is_spiderman else 0
    open = [(root.path_cost + h_root, h_root, root_tie, next(counter), root)]
    best_g = {root.state: root.path_cost}

    while open:
        _, _, _, _, sigma = heapq.heappop(open)
        if sigma.path_cost > best_g[sigma.state]:
            continue
        if problem.goal_test(sigma.state):
            return sigma # Return the goal node if found - not the path to the goal node.

        if is_spiderman:
            g_prime = sigma.path_cost + 1
            for action, state_prime in problem._search_successors(sigma.state):
                if g_prime < best_g.get(state_prime, math.inf):
                    best_g[state_prime] = g_prime
                    sigma_prime = search.Node(state_prime, sigma, action, g_prime)
                    h_sigma_prime = heuristic(sigma_prime)
                    if h_sigma_prime < math.inf:
                        heapq.heappush(
                            open,
                            (g_prime + h_sigma_prime, h_sigma_prime, -state_prime[1], next(counter), sigma_prime),
                        )
        else:
            for sigma_prime in sigma.expand(problem):
                state_prime = sigma_prime.state
                g_prime = sigma_prime.path_cost
                if g_prime < best_g.get(state_prime, math.inf):
                    best_g[state_prime] = g_prime
                    h_sigma_prime = heuristic(sigma_prime)
                    if h_sigma_prime < math.inf:
                        heapq.heappush(open, (g_prime + h_sigma_prime, h_sigma_prime, 0, next(counter), sigma_prime))

    return None
