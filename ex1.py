import search
import math
import itertools
import heapq
from bisect import bisect_left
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
        for name, patrol in initial["villains"].items():
            path = tuple(tuple(location) for location in patrol)
            # Walk back along the same path without repeating the endpoints.
            self.villain_cycles[name] = path + path[-2:0:-1]
        self.patrol_period = math.lcm(*(len(cycle) for cycle in self.villain_cycles.values()))
        self._villain_damage_by_phase: dict[int, dict[tuple[int, int], int]] = {}

        self.web_caches = {
            tuple(cache["location"]): (index, cache["refill_amount"], cache["cooldown"])
            for index, cache in enumerate(initial["web_caches"])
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
        while self._fluid_table is not None:
            try:
                return self._fluid_table.travel_turns(location, fluid, cooldowns) + 1
            except _TableBudgetReached:
                self._fallback_to_tier2()
        return self.min_swings_to_goal.get(location, math.inf) + 1


class _TableBudgetReached(Exception):
    """Use the terrain estimate when the optional fluid table exceeds its budget."""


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

    def travel_turns_nonblocking(self, tile, fluid, cooldowns):
        """Return (turns_lower_bound, is_exact) without advancing the DP table."""
        cell = tile[0] * self._stride + tile[1]
        best_needed = self._best_needed
        if best_needed[cell] > fluid:
            if not self._layer:
                return math.inf, True
            return self._turns + 1, False
        labels = self.labels[cell]
        index = bisect_left(labels, (-fluid,))
        estimate = labels[index][1] if index < len(labels) else math.inf
        if estimate == math.inf:
            return math.inf, True
        by_tile = self.variants[cell]
        if by_tile is not None:
            for cache_index, timers in by_tile.items():
                state_id = timers.get(cooldowns[cache_index])
                if state_id is not None:
                    if best_needed[state_id] > fluid:
                        if not self._layer:
                            return math.inf, True
                        return self._turns + 1, False
                    v_labels = self.labels[state_id]
                    v_idx = bisect_left(v_labels, (-fluid,))
                    alt = v_labels[v_idx][1] if v_idx < len(v_labels) else math.inf
                    if alt > estimate:
                        estimate = alt
                        if estimate == math.inf:
                            return math.inf, True
        return estimate, True


def create_spiderman_problem(game):
    return SpiderManProblem(game)


def astar_search(problem, heuristic):
    """Return the goal node if found, None otherwise."""
    # Break f-ties toward smaller h (deeper g), then higher web fluid, then FIFO.
    counter = itertools.count()
    is_spiderman = type(problem) is SpiderManProblem
    use_deferred = (
        is_spiderman
        and getattr(heuristic, "__self__", None) is problem
        and getattr(heuristic, "__func__", None) is SpiderManProblem.h
    )
    root = search.Node(problem.initial)
    h_root = heuristic(root)
    if h_root == math.inf:
        return None
    root_tie = -root.state[1] if is_spiderman else 0

    if use_deferred:
        open = [(root.path_cost + h_root, h_root, root_tie, next(counter), root, True)]
        best_g = {root.state: root.path_cost}
        destination = problem.destination

        while open:
            _, h_val, _, _, sigma, is_exact = heapq.heappop(open)
            if sigma.path_cost > best_g[sigma.state]:
                continue
            if not is_exact:
                h_new = problem.h(sigma)
                if h_new == math.inf:
                    continue
                if h_new > h_val:
                    heapq.heappush(
                        open,
                        (sigma.path_cost + h_new, h_new, -sigma.state[1], next(counter), sigma, True),
                    )
                    continue
            if sigma.state[-1]:
                return sigma

            g_prime = sigma.path_cost + 1
            table = problem._fluid_table
            for action, state_prime in problem._search_successors(sigma.state):
                if g_prime < best_g.get(state_prime, math.inf):
                    best_g[state_prime] = g_prime
                    sigma_prime = search.Node(state_prime, sigma, action, g_prime)
                    if state_prime[-1]:
                        h_sigma_prime, child_exact = 0, True
                    elif state_prime[0] == destination:
                        h_sigma_prime, child_exact = 1, True
                    elif table is not None:
                        est, child_exact = table.travel_turns_nonblocking(
                            state_prime[0], state_prime[1], state_prime[3]
                        )
                        h_sigma_prime = est + 1 if est < math.inf else math.inf
                    else:
                        h_sigma_prime, child_exact = problem.h(sigma_prime), True
                    if h_sigma_prime < math.inf:
                        heapq.heappush(
                            open,
                            (
                                g_prime + h_sigma_prime,
                                h_sigma_prime,
                                -state_prime[1],
                                next(counter),
                                sigma_prime,
                                child_exact,
                            ),
                        )
        return None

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
