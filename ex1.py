import search
import random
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
        self.city_map = tuple(tuple(row) for row in initial["map"])
        self.heights = tuple(tuple(row) for row in initial["heights"])
        self.spiderman = dict(initial["spiderman"])
        self.spiderman["starting_location"] = tuple(self.spiderman["starting_location"])
        self.swing_range = self.spiderman["swing_range"]
        self.max_web_fluid = self.spiderman["max_web_fluid"]
        self.villain_damage = self.spiderman["villain_damage"]

        # The reachable swing destinations and their costs depend only on the map.
        city_map = self.city_map
        heights = self.heights
        swing_range = self.swing_range
        rows = len(city_map)
        columns = len(city_map[0])
        last_row = rows - 1
        last_col = columns - 1
        swing_costs = {}
        for row, tiles in enumerate(city_map):
            row_heights = heights[row]
            up_limit = swing_range if row >= swing_range else row
            down_limit = swing_range if last_row - row >= swing_range else last_row - row
            for column, tile in enumerate(tiles):
                if tile == "I":
                    continue
                location = (row, column)
                if tile == "D":
                    self.destination = location

                h0 = row_heights[column]
                costs = {}
                for distance in range(1, up_limit + 1):
                    tr = row - distance
                    if city_map[tr][column] == "I":
                        break
                    h1 = heights[tr][column]
                    costs[(tr, column)] = distance + (h1 - h0) if h1 > h0 else distance
                for distance in range(1, down_limit + 1):
                    tr = row + distance
                    if city_map[tr][column] == "I":
                        break
                    h1 = heights[tr][column]
                    costs[(tr, column)] = distance + (h1 - h0) if h1 > h0 else distance
                left_limit = swing_range if column >= swing_range else column
                for distance in range(1, left_limit + 1):
                    tc = column - distance
                    if tiles[tc] == "I":
                        break
                    h1 = row_heights[tc]
                    costs[(row, tc)] = distance + (h1 - h0) if h1 > h0 else distance
                right_limit = swing_range if last_col - column >= swing_range else last_col - column
                for distance in range(1, right_limit + 1):
                    tc = column + distance
                    if tiles[tc] == "I":
                        break
                    h1 = row_heights[tc]
                    costs[(row, tc)] = distance + (h1 - h0) if h1 > h0 else distance
                swing_costs[location] = costs
        self.swing_costs = swing_costs

        self._min_swings_to_goal = None

        self.villain_cycles: dict[str, tuple[tuple[int, int], ...]] = {}
        for name, patrol in initial["villains"].items():
            path = tuple(tuple(location) for location in patrol)
            # Walk back along the same path without repeating the endpoints.
            self.villain_cycles[name] = path + path[-2:0:-1]
        self.patrol_period = math.lcm(*(len(cycle) for cycle in self.villain_cycles.values()))
        self.villain_positions_by_phase: dict[int, dict[str, tuple[int, int]]] = {}
        self._villain_damage_by_phase: dict[int, dict[tuple[int, int], int]] = {}
        self.get_villain_positions(0)

        self.web_caches = {
            tuple(cache["location"]): (index, cache["refill_amount"], cache["cooldown"])
            for index, cache in enumerate(initial["web_caches"])
        }

        # State fields: location, web fluid, patrol phase, cache cooldowns, finished.
        initial_state = (
            self.spiderman["starting_location"],
            self.spiderman["starting_web_fluid"],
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
            reverse_swings = {location: [] for location in self.swing_costs}
            for source, targets in self.swing_costs.items():
                for target, cost in targets.items():
                    if cost <= self.max_web_fluid:
                        reverse_swings[target].append(source)
            distances = {self.destination: 0}
            frontier = deque([self.destination])
            while frontier:
                target = frontier.popleft()
                next_swings = distances[target] + 1
                for source in reverse_swings[target]:
                    if source not in distances:
                        distances[source] = next_swings
                        frontier.append(source)
            self._min_swings_to_goal = distances
        return self._min_swings_to_goal

    def get_villain_positions(self, turn: int) -> dict[str, tuple[int, int]]:
        """Return each villain's location after turn actions; turn 0 is the start."""
        if turn < 0:
            raise ValueError("turn must be non-negative")
        # Patrols repeat, so equivalent turns share one cached entry.
        phase = turn % self.patrol_period
        if phase not in self.villain_positions_by_phase:
            self.villain_positions_by_phase[phase] = {
                name: cycle[phase % len(cycle)]
                for name, cycle in self.villain_cycles.items()
            }
        # Callers can inspect or modify the returned dictionary without changing the cache.
        return self.villain_positions_by_phase[phase].copy()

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

        candidates = [("swing", target) for target in self.swing_costs[location]]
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
            fluid -= self.swing_costs[location][target]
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

        for target, cost in self.swing_costs[location].items():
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
        self.free = {}
        self.variants = {}
        self._incoming, self._refills = self._reverse_edges(problem, deadline, track_cooldowns)
        num_states = len(self._incoming)
        goal = self.free[problem.destination]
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
        damage = {}
        villain_dmg = problem.villain_damage
        for cycle in problem.villain_cycles.values():
            tile = cycle[0]
            if all(position == tile for position in cycle):
                damage[tile] = damage.get(tile, 0) + villain_dmg

        swing_costs = problem.swing_costs
        capacity = problem.max_web_fluid
        web_caches = problem.web_caches
        destination = problem.destination
        free = self.free

        tiles = list(swing_costs)
        num_tiles = len(tiles)
        for idx, tile in enumerate(tiles):
            free[tile] = idx
        dest_id = free[destination]

        incoming = [[] for _ in range(num_tiles)]
        refills = [None] * num_tiles
        edge_count = 0

        if not track_cooldowns:
            # 0-timer fluid-only relaxation: one state per tile, no cooldown variants.
            for tile_id, tile in enumerate(tiles):
                if not (tile_id & 255) and perf_counter() >= deadline:
                    raise _TableBudgetReached
                if tile_id == dest_id:
                    continue
                for target, cost in swing_costs[tile].items():
                    spend = cost + damage.get(target, 0)
                    if spend <= capacity:
                        incoming[free[target]].append((tile_id, spend))
                        edge_count += 1
                cache = web_caches.get(tile)
                if cache is not None:
                    dmg = damage.get(tile, 0)
                    bucket = refills[tile_id]
                    if bucket is None:
                        refills[tile_id] = [(tile_id, dmg, cache[1])]
                    else:
                        bucket.append((tile_id, dmg, cache[1]))
                    edge_count += 1
                if edge_count >= 1_000_000:
                    raise _TableBudgetReached
            return incoming, refills

        variants = self.variants
        reach = problem.swing_range
        reach_m1 = reach - 1
        timer_states = []

        def get_variant(target_id, target, cache_tile_id, cache_r, cache_c, cache_index, rem):
            by_tile = variants.get(target)
            if by_tile is None:
                sid = len(incoming)
                variants[target] = {cache_index: {rem: sid}}
                timer_states.append((sid, target_id, target, cache_tile_id, cache_r, cache_c, cache_index, rem))
                incoming.append([])
                refills.append(None)
                return sid
            timers = by_tile.get(cache_index)
            if timers is None:
                sid = len(incoming)
                by_tile[cache_index] = {rem: sid}
                timer_states.append((sid, target_id, target, cache_tile_id, cache_r, cache_c, cache_index, rem))
                incoming.append([])
                refills.append(None)
                return sid
            sid = timers.get(rem)
            if sid is None:
                sid = len(incoming)
                timers[rem] = sid
                timer_states.append((sid, target_id, target, cache_tile_id, cache_r, cache_c, cache_index, rem))
                incoming.append([])
                refills.append(None)
            return sid

        # Pass 1: precompute valid swings/metadata per tile and emit all free-state edges.
        tile_swings = [None] * num_tiles
        tile_damage = [0] * num_tiles
        tile_cache = [None] * num_tiles
        for tile_id, tile in enumerate(tiles):
            if not (tile_id & 255) and perf_counter() >= deadline:
                raise _TableBudgetReached
            if tile_id == dest_id:
                continue
            swings = []
            for target, cost in swing_costs[tile].items():
                spend = cost + damage.get(target, 0)
                if spend <= capacity:
                    target_id = free[target]
                    swings.append((target_id, target, spend))
                    incoming[target_id].append((tile_id, spend))
            tile_swings[tile_id] = swings
            edge_count += len(swings)

            dmg = damage.get(tile, 0)
            tile_damage[tile_id] = dmg
            cache = web_caches.get(tile)
            if cache is not None:
                tile_cache[tile_id] = cache
                cache_index, amount, cooldown = cache
                if cooldown > 0:
                    dest = get_variant(tile_id, tile, tile_id, tile[0], tile[1], cache_index, cooldown)
                else:
                    dest = tile_id
                bucket = refills[dest]
                if bucket is None:
                    refills[dest] = [(tile_id, dmg, amount)]
                else:
                    bucket.append((tile_id, dmg, amount))
                edge_count += 1
            if edge_count >= 1_000_000:
                raise _TableBudgetReached

        # Pass 2: expand discovered cooldown timer states (appended in place).
        for idx, (sid, tile_id, tile, cache_tile_id, cache_r, cache_c, cache_index, remaining) in enumerate(timer_states):
            if not (idx & 255) and perf_counter() >= deadline:
                raise _TableBudgetReached
            swings = tile_swings[tile_id]
            dmg = tile_damage[tile_id]
            if remaining == 1:
                for target_id, _, spend in swings:
                    incoming[target_id].append((sid, spend))
                incoming[tile_id].append((sid, dmg))
            else:
                next_rem = remaining - 1
                for target_id, target, spend in swings:
                    if target_id == dest_id:
                        dest = target_id
                    elif target_id == cache_tile_id:
                        dest = get_variant(target_id, target, cache_tile_id, cache_r, cache_c, cache_index, next_rem)
                    else:
                        tr, tc = target
                        dr = tr - cache_r
                        if dr < 0:
                            dr = -dr
                        dc = tc - cache_c
                        if dc < 0:
                            dc = -dc
                        if (dr + reach_m1) // reach + (dc + reach_m1) // reach >= next_rem:
                            dest = target_id
                        else:
                            dest = get_variant(target_id, target, cache_tile_id, cache_r, cache_c, cache_index, next_rem)
                    incoming[dest].append((sid, spend))

                if tile_id == cache_tile_id:
                    wait_dest = get_variant(tile_id, tile, cache_tile_id, cache_r, cache_c, cache_index, next_rem)
                else:
                    tr, tc = tile
                    dr = tr - cache_r
                    if dr < 0:
                        dr = -dr
                    dc = tc - cache_c
                    if dc < 0:
                        dc = -dc
                    if (dr + reach_m1) // reach + (dc + reach_m1) // reach >= next_rem:
                        wait_dest = tile_id
                    else:
                        wait_dest = get_variant(tile_id, tile, cache_tile_id, cache_r, cache_c, cache_index, next_rem)
                incoming[wait_dest].append((sid, dmg))

            edge_count += len(swings) + 1
            cache = tile_cache[tile_id]
            if cache is not None and tile_id != cache_tile_id:
                new_index, amount, cooldown = cache
                if cooldown > 0:
                    dest = get_variant(tile_id, tile, tile_id, tile[0], tile[1], new_index, cooldown)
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

        return incoming, refills

    def _advance(self, deadline):
        # Expand one backward turn layer; more turns help only if they reduce required fluid.
        if perf_counter() >= deadline:
            raise _TableBudgetReached
        incoming = self._incoming
        refills = self._refills
        best_needed = self._best_needed
        capacity = self._capacity
        label_count = self._label_count
        following = {}
        ops = 0
        for target, needed in self._layer.items():
            edges = incoming[target]
            ops += len(edges)
            if ops >= 1024:
                ops = 0
                if perf_counter() >= deadline:
                    raise _TableBudgetReached
                if label_count + len(following) >= 500_000:
                    raise _TableBudgetReached
            for source, spend in edges:
                required = needed + spend
                if required < best_needed[source]:
                    best_needed[source] = required
                    following[source] = required
            refill_edges = refills[target]
            if refill_edges is not None:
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
        estimate = self._first_affordable(self.free[tile], fluid)
        if estimate == math.inf:
            return math.inf
        for cache_index, timers in self.variants.get(tile, {}).items():
            state_id = timers.get(cooldowns[cache_index])
            if state_id is not None:
                estimate = max(estimate, self._first_affordable(state_id, fluid))
                if estimate == math.inf:
                    return math.inf
        return estimate


def create_spiderman_problem(game):
    return SpiderManProblem(game)

def f(node, heuristic):
    """Return the estimated total cost of a node."""
    return node.path_cost + heuristic(node)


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
