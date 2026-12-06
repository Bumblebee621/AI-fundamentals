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

        # Sentinel-padded flat height and compact passable-tile ID grids (-1 for walls/borders).
        rows = len(city_map)
        cols = len(city_map[0])
        stride = cols + 1
        grid_size = (rows + 1) * stride
        grid_h = [-1] * grid_size
        grid_id = [-1] * grid_size
        destination = None
        dest_id = -1
        num_passable = 0
        for r, (row_tiles, row_heights) in enumerate(zip(city_map, heights)):
            base = r * stride
            for c, (t, h) in enumerate(zip(row_tiles, row_heights)):
                if t != "I":
                    cell = base + c
                    grid_h[cell] = h
                    grid_id[cell] = num_passable
                    if t == "D":
                        destination = (r, c)
                        dest_id = num_passable
                    num_passable += 1

        self._rows = rows
        self._cols = cols
        self._stride = stride
        self._grid_h = grid_h
        self._grid_id = grid_id
        self._num_passable = num_passable
        self.destination = destination
        self._dest_id = dest_id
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
        initial_state = (
            tuple(spiderman["starting_location"]),
            spiderman["starting_web_fluid"],
            0,
            (0,) * len(self.web_caches),
            False,
        )
        super().__init__(initial_state)
        self._table_tier = 1
        try:
            self._fluid_table = _FluidTable(self, setup_deadline, track_cooldowns=True)
        except _TableBudgetReached:
            self._fallback_to_tier2()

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
        self._stride = problem._stride
        self._grid_id = problem._grid_id
        num_free = problem._num_passable
        self.variants = [None] * num_free
        self._stationary_dmg, self._incoming, self._refills = self._reverse_edges(
            problem, deadline, track_cooldowns
        )
        num_states = len(self._incoming)
        goal = problem._dest_id
        capacity = problem.max_web_fluid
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

    def _reverse_edges(self, problem, deadline, track_cooldowns=True):
        self._check_time(deadline)
        rows = problem._rows
        cols = problem._cols
        stride = self._stride
        grid_h = problem._grid_h
        grid_id = self._grid_id
        num_free = problem._num_passable
        dest_id = problem._dest_id
        capacity = problem.max_web_fluid
        reach = problem.swing_range
        villain_dmg = problem.villain_damage

        dmg_by_state = None
        for cycle in problem.villain_cycles.values():
            tile = cycle[0]
            if all(position == tile for position in cycle):
                if dmg_by_state is None:
                    dmg_by_state = [0] * num_free
                tid = grid_id[tile[0] * stride + tile[1]]
                if tid >= 0:
                    dmg_by_state[tid] += villain_dmg

        incoming = [{} for _ in range(num_free)]
        refills = [None] * num_free
        edge_count = 0

        # Pass 1: build free-state reverse swing dicts directly from grid_h/grid_id in one pairwise scan.
        r_eff = reach if reach <= capacity else capacity
        if r_eff > 0:
            no_climb_cap = r_eff + max(grid_h) <= capacity
            # Horizontal scan
            for r in range(rows):
                if not (r & 63) and perf_counter() >= deadline:
                    raise _TableBudgetReached
                base = r * stride
                run_s = base
                if no_climb_cap:
                    for u_cell in range(base, base + cols):
                        hu = grid_h[u_cell]
                        if hu < 0:
                            run_s = u_cell + 1
                            continue
                        uid = grid_id[u_cell]
                        inc_u = incoming[uid]
                        lo = u_cell - r_eff
                        if lo < run_s:
                            lo = run_s
                        for v_cell in range(lo, u_cell):
                            vid = grid_id[v_cell]
                            hv = grid_h[v_cell]
                            d = u_cell - v_cell
                            if hu == hv:
                                inc_u[vid] = d
                                incoming[vid][uid] = d
                            elif hu > hv:
                                inc_u[vid] = d + hu - hv
                                incoming[vid][uid] = d
                            else:
                                inc_u[vid] = d
                                incoming[vid][uid] = d + hv - hu
                        edge_count += 2 * (u_cell - lo)
                else:
                    for u_cell in range(base, base + cols):
                        hu = grid_h[u_cell]
                        if hu < 0:
                            run_s = u_cell + 1
                            continue
                        uid = grid_id[u_cell]
                        inc_u = incoming[uid]
                        lo = u_cell - r_eff
                        if lo < run_s:
                            lo = run_s
                        for v_cell in range(lo, u_cell):
                            vid = grid_id[v_cell]
                            hv = grid_h[v_cell]
                            d = u_cell - v_cell
                            if hu == hv:
                                inc_u[vid] = d
                                incoming[vid][uid] = d
                                edge_count += 2
                            elif hu > hv:
                                c_vu = d + hu - hv
                                if c_vu <= capacity:
                                    inc_u[vid] = c_vu
                                    edge_count += 1
                                incoming[vid][uid] = d
                                edge_count += 1
                            else:
                                inc_u[vid] = d
                                edge_count += 1
                                c_uv = d + hv - hu
                                if c_uv <= capacity:
                                    incoming[vid][uid] = c_uv
                                    edge_count += 1
                if edge_count >= 1_000_000:
                    raise _TableBudgetReached

            # Vertical scan
            max_step = r_eff * stride
            end_cell = rows * stride
            for c in range(cols):
                if not (c & 63) and perf_counter() >= deadline:
                    raise _TableBudgetReached
                run_s = c
                if no_climb_cap:
                    for u_cell in range(c, end_cell, stride):
                        hu = grid_h[u_cell]
                        if hu < 0:
                            run_s = u_cell + stride
                            continue
                        uid = grid_id[u_cell]
                        inc_u = incoming[uid]
                        lo = u_cell - max_step
                        if lo < run_s:
                            lo = run_s
                        d = (u_cell - lo) // stride
                        edge_count += 2 * d
                        for v_cell in range(lo, u_cell, stride):
                            vid = grid_id[v_cell]
                            hv = grid_h[v_cell]
                            if hu == hv:
                                inc_u[vid] = d
                                incoming[vid][uid] = d
                            elif hu > hv:
                                inc_u[vid] = d + hu - hv
                                incoming[vid][uid] = d
                            else:
                                inc_u[vid] = d
                                incoming[vid][uid] = d + hv - hu
                            d -= 1
                else:
                    for u_cell in range(c, end_cell, stride):
                        hu = grid_h[u_cell]
                        if hu < 0:
                            run_s = u_cell + stride
                            continue
                        uid = grid_id[u_cell]
                        inc_u = incoming[uid]
                        lo = u_cell - max_step
                        if lo < run_s:
                            lo = run_s
                        d = (u_cell - lo) // stride
                        for v_cell in range(lo, u_cell, stride):
                            vid = grid_id[v_cell]
                            hv = grid_h[v_cell]
                            if hu == hv:
                                inc_u[vid] = d
                                incoming[vid][uid] = d
                                edge_count += 2
                            elif hu > hv:
                                c_vu = d + hu - hv
                                if c_vu <= capacity:
                                    inc_u[vid] = c_vu
                                    edge_count += 1
                                incoming[vid][uid] = d
                                edge_count += 1
                            else:
                                inc_u[vid] = d
                                edge_count += 1
                                c_uv = d + hv - hu
                                if c_uv <= capacity:
                                    incoming[vid][uid] = c_uv
                                    edge_count += 1
                            d -= 1
                if edge_count >= 1_000_000:
                    raise _TableBudgetReached

        web_caches = problem.web_caches
        if not track_cooldowns:
            for (r, c), (_, amount, _) in web_caches.items():
                tid = grid_id[r * stride + c]
                if tid < 0 or tid == dest_id:
                    continue
                dmg = dmg_by_state[tid] if dmg_by_state is not None else 0
                bucket = refills[tid]
                if bucket is None:
                    refills[tid] = [(tid, dmg, amount)]
                else:
                    bucket.append((tid, dmg, amount))
            return dmg_by_state, incoming, refills

        variants = self.variants
        timer_states = []

        def get_variant(target_id, target_cell, tr, tc, cache_tile_id, cache_r, cache_c, cache_index, rem):
            by_tile = variants[target_id]
            if by_tile is None:
                timers = {}
                variants[target_id] = {cache_index: timers}
            else:
                timers = by_tile.get(cache_index)
                if timers is None:
                    timers = {}
                    by_tile[cache_index] = timers
                else:
                    sid = timers.get(rem)
                    if sid is not None:
                        return sid
            sid = len(incoming)
            timers[rem] = sid
            timer_states.append((sid, target_id, target_cell, tr, tc, cache_tile_id, cache_r, cache_c, cache_index, rem))
            incoming.append({})
            refills.append(None)
            if dmg_by_state is not None:
                dmg_by_state.append(dmg_by_state[target_id])
            return sid

        caches_by_id = {}
        for (r, c), info in web_caches.items():
            cell = r * stride + c
            tid = grid_id[cell]
            if tid < 0 or tid == dest_id:
                continue
            caches_by_id[tid] = info
            cache_index, amount, cooldown = info
            dmg = dmg_by_state[tid] if dmg_by_state is not None else 0
            if cooldown > 0:
                dest = get_variant(tid, cell, r, c, tid, r, c, cache_index, cooldown)
            else:
                dest = tid
            bucket = refills[dest]
            if bucket is None:
                refills[dest] = [(tid, dmg, amount)]
            else:
                bucket.append((tid, dmg, amount))
            edge_count += 1

        # Pass 2: expand discovered cooldown timer states directly from grid_h/grid_id.
        cached_swings = {}
        dirs = ((-1, 0, -stride), (1, 0, stride), (0, -1, -1), (0, 1, 1))
        for idx, (sid, tile_id, cell, r, c, cache_tile_id, cache_r, cache_c, cache_index, remaining) in enumerate(timer_states):
            if not (idx & 4095) and perf_counter() >= deadline:
                raise _TableBudgetReached
            swings = cached_swings.get(tile_id)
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
                            swings.append((grid_id[pos], pos, r + dr * d, c + dc * d, cost))
                cached_swings[tile_id] = swings

            if remaining == 1:
                for target_id, _, _, _, cost in swings:
                    incoming[target_id][sid] = cost
                incoming[tile_id][sid] = 0
            elif remaining == 2:
                for target_id, target_cell, tr, tc, cost in swings:
                    if target_id == cache_tile_id:
                        dest = get_variant(target_id, target_cell, tr, tc, cache_tile_id, cache_r, cache_c, cache_index, 1)
                    else:
                        dest = target_id
                    incoming[dest][sid] = cost
                wait_dest = (
                    get_variant(tile_id, cell, r, c, cache_tile_id, cache_r, cache_c, cache_index, 1)
                    if tile_id == cache_tile_id
                    else tile_id
                )
                incoming[wait_dest][sid] = 0
            else:
                next_rem = remaining - 1
                for target_id, target_cell, tr, tc, cost in swings:
                    if target_id == dest_id:
                        dest = target_id
                    elif target_id == cache_tile_id:
                        dest = get_variant(target_id, target_cell, tr, tc, cache_tile_id, cache_r, cache_c, cache_index, next_rem)
                    elif (
                        (tr == cache_r and -reach <= tc - cache_c <= reach)
                        or (tc == cache_c and -reach <= tr - cache_r <= reach)
                    ):
                        dest = get_variant(target_id, target_cell, tr, tc, cache_tile_id, cache_r, cache_c, cache_index, next_rem)
                    else:
                        dest = target_id
                    incoming[dest][sid] = cost

                wait_dest = get_variant(tile_id, cell, r, c, cache_tile_id, cache_r, cache_c, cache_index, next_rem)
                incoming[wait_dest][sid] = 0

            edge_count += len(swings) + 1
            cache = caches_by_id.get(tile_id)
            if cache is not None and tile_id != cache_tile_id:
                new_index, amount, cooldown = cache
                dmg = dmg_by_state[tile_id] if dmg_by_state is not None else 0
                if cooldown > 0:
                    dest = get_variant(tile_id, cell, r, c, tile_id, r, c, new_index, cooldown)
                else:
                    dest = tile_id
                bucket = refills[dest]
                if bucket is None:
                    refills[dest] = [(sid, dmg, amount)]
                else:
                    bucket.append((sid, dmg, amount))
                edge_count += 1
            if edge_count >= 1_000_000:
                raise _TableBudgetReached

        return dmg_by_state, incoming, refills

    def _advance(self, deadline):
        # Expand one backward turn layer; more turns help only if they reduce required fluid.
        if perf_counter() >= deadline:
            raise _TableBudgetReached
        incoming = self._incoming
        dmg_by_state = self._stationary_dmg
        refills = self._refills
        best_needed = self._best_needed
        capacity = self._capacity
        label_count = self._label_count
        following = {}
        if dmg_by_state is None:
            for target, needed in self._layer.items():
                for source, spend in incoming[target].items():
                    required = needed + spend
                    if required < best_needed[source]:
                        best_needed[source] = required
                        following[source] = required
                refill_edges = refills[target]
                if refill_edges is not None:
                    for source, spend, refill in refill_edges:
                        before_spending = needed + spend
                        if before_spending <= capacity:
                            required = before_spending - refill
                            if required < 0:
                                required = 0
                            if required < best_needed[source]:
                                best_needed[source] = required
                                following[source] = required
        else:
            for target, needed in self._layer.items():
                base = needed + dmg_by_state[target]
                if base <= capacity:
                    for source, spend in incoming[target].items():
                        required = base + spend
                        if required < best_needed[source]:
                            best_needed[source] = required
                            following[source] = required
                refill_edges = refills[target]
                if refill_edges is not None:
                    for source, spend, refill in refill_edges:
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
            self._incoming = None
            self._refills = None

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
        tid = self._grid_id[tile[0] * self._stride + tile[1]]
        estimate = self._first_affordable(tid, fluid)
        if estimate == math.inf:
            return math.inf
        by_tile = self.variants[tid]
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


def astar_search(problem, heuristic):
    """Return the goal node if found, None otherwise."""
    # Break f-ties toward smaller h (deeper g), then higher web fluid, then FIFO.
    counter = itertools.count()
    is_spiderman = type(problem) is SpiderManProblem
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
