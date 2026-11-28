"""single_player3.py - CPU opponent (MCTS) and the single-player game page (replaces single_player2.py).

Public API:
  make_nice_state(boards, factories, pot) -> {"Scores","Gameboards","Towers","Factories","Pot"} (scores + colour names)
  DIFFICULTY  - per-difficulty config: c_param, rollout_moves, potential_weight, opponent_weight, visits, greedy_temp
  CpuTurn(state, prev_player, cpu_idx, difficulty, round_number)
    cpu_idx is the 0-based index of the CPU choosing a move; prev_player is (cpu_idx - 1) % n.
    .step(n_iters)  run MCTS iterations; .run(seconds)  search for a time slice; .visits  root visits
    .best_move()  most-visited move: (source_idx, colour, tower_cat). source_idx == len(factories) is the pot;
    colour "one" is the forced take of the first-player token.
  SearchContext(boards, difficulty, round_number, scores=None), Node(state, prev_player, ctx), MCTS(ctx)
  SinglePlayer()  - SeatedGame("single_player"); created once and kept (registered "once").
    player 1 ("You") is human; players 2.. are "CPU n". Own hooks: start_next_turn, can_interact (human
    turn only), begin_next_round; the other turn/scoring hooks come from SeatedGame.
    Every CPU move takes THINK_SECONDS of playable time, whatever the difficulty: the CPU searches for
    SLICE_SECONDS each frame (not a fixed batch per frame) and plays its most-visited move when the time is up.

Search state is (sources, towers, left, holder), all tuples so states can be shared between nodes:
  sources  one 6-tuple of tile counts per factory and the pot last: five TILE_COLOURS counts, then the
           first-player token (0/1)
  towers   per player a 6-tuple: minus-tower tile count, then rows 1-5 as colour * 8 + tiles (0 = empty row)
  left     tiles (and the token) still on the table; 0 = the round is over
  holder   seat that took the first-player token this round (-1 = still in the pot); worth FIRST_TOKEN_BONUS
           unless some player will have a full wall row (the game ends, so going first is worthless)
A wall is five row bitmasks (the board layout fixes every cell's colour), so legality and scoring are table lookups.
A player's reward depends only on their own towers, so it is cached per search (one move changes one player).

Uses from globals3: MINUS_SCORES, SeatedGame, TILE_COLOURS, WALL_COL, game_state
"""

import math
import random
import time
from itertools import accumulate

from globals3 import MINUS_SCORES, SeatedGame, TILE_COLOURS, WALL_COL, game_state

THINK_SECONDS = 1.2          # every CPU move takes this long (playable time), whatever the difficulty
SLICE_SECONDS = 0.025        # search time per frame; the rest of the ~33 ms frame is left for drawing
FIRST_TOKEN_BONUS = 0.5      # small reward for holding the first-player token (goes first next round); 0 if the game ends this round
EASY_SCORE_EXPONENT = 0.3    # Easy values a tile's wall score as score ** this (0.5 = square root): big scores still stand out
EXACT_TILE_SCORE = True      # real Azul rule; False = legacy h+v-1 rule the difficulty tuning was done against
GREEDY_SAMPLES = 4           # rollout candidates scored per step when a difficulty has a greedy_temp
MINUS_PENALTIES = list(accumulate(MINUS_SCORES))  # running total: -1, -2, -4, ...

ONE = 5                                    # colour index of the first-player token
ALL_COLOURS = TILE_COLOURS + ["one"]
TILE_INDEX = {colour: i for i, colour in enumerate(TILE_COLOURS)}
ZERO = (0,) * 6                            # an empty factory

# visits = root-visit cap base (minus 50 per player) for Easy/Medium, which keeps them as strong as they were tuned
# to be now that every difficulty searches for the same time; None = no cap (Hard/Evil use all of it).
# Hard/Evil use max^n: every player in the tree maximises their own reward minus opponent_weight x the others' average.
# top_share: Easy/Medium pick randomly among this share of their moves (best first, at least 1; 0.2 of 20 moves = 4,
# of 5 moves = 1); None = always the best move.
# greedy_temp (Hard/Evil): rollouts score GREEDY_SAMPLES random candidate moves by the mover's reward and pick one
# with probability ~ exp(reward / temp); lower = greedier, None = uniformly random rollouts.
DIFFICULTY = {
    "easy": {"c_param": 4, "rollout_moves": 0, "potential_weight": 0.0, "opponent_weight": 0.0, "visits": 250,
             "top_share": 0.8, "greedy_temp": None},
    "medium": {"c_param": 2.5, "rollout_moves": 2, "potential_weight": 0.2, "opponent_weight": 0.3, "visits": 500,
               "top_share": 0.6, "greedy_temp": None},
    "hard": {"c_param": 1.4, "rollout_moves": 5, "potential_weight": 0.4, "opponent_weight": 0.7, "visits": 10000,
             "top_share": None, "greedy_temp": 1.5},
    "evil": {"c_param": 1.4, "rollout_moves": 5, "potential_weight": 0.4, "opponent_weight": 0.7, "visits": 10000,
             "top_share": None, "greedy_temp": 1.5},
}

# ---- lookup tables over a 5-bit mask (a wall row, a wall column, or a colour's rows) ----
POP = [bin(m).count("1") for m in range(32)]
PROG = [sum(r + 1 for r in range(5) if m >> r & 1) for m in range(32)]   # row-weighted fill: 15 = full
P5 = [(p / 15) ** 5 for p in PROG]


def _run(mask, pos):
    """Length of the run of set bits through pos (pos itself counts)."""
    n, c = 1, pos - 1
    while c >= 0 and mask >> c & 1:
        n, c = n + 1, c - 1
    c = pos + 1
    while c < 5 and mask >> c & 1:
        n, c = n + 1, c + 1
    return n


RUN = [[_run(m, p) for p in range(5)] for m in range(32)]
COL = [[WALL_COL[r][colour] for colour in TILE_COLOURS] for r in range(5)]   # COL[row][colour index] = wall column


def tile_score(rows, cols, row, col):
    """Score of the tile just set at (row, col); same rule as globals3.wall_tile_score."""
    h, v = RUN[rows[row]][col], RUN[cols[col]][row]
    return h + v if EXACT_TILE_SCORE and h > 1 and v > 1 else h + v - 1


def make_nice_state(game_boards, factories, pot):
    """Convert the game objects into plain lists of colour names (CpuTurn packs them for the search)."""
    return {
        "Scores": [board.score for board in game_boards],
        "Gameboards": [board.colour_grid() for board in game_boards],
        "Towers": [[[tile.colour for tile in tower.tiles] for tower in board.towers] for board in game_boards],
        "Factories": [[t.colour for t in factory.tiles] for factory in factories],
        "Pot": [t.colour for t in pot.tiles],
    }


def compact_state(state):
    """make_nice_state's dict -> the (sources, towers, left, holder) search state (holder: seat with the token, -1 = none)."""
    def counts(tiles):
        out = [0] * 6
        for colour in tiles:
            out[TILE_INDEX.get(colour, ONE)] += 1
        return tuple(out)

    sources = tuple(counts(f) for f in state["Factories"]) + (counts(state["Pot"]),)
    towers = tuple((len(t[0]),) + tuple((TILE_INDEX[row[0]] << 3 | len(row)) if row else 0 for row in t[1:])
                   for t in state["Towers"])
    holder = next((i for i, t in enumerate(state["Towers"]) if "one" in t[0]), -1)
    return sources, towers, sum(map(sum, sources)), holder


class SearchContext:
    """Per-turn constants shared by every node (difficulty, round number, the walls as bitmasks), the move
    generator, the transition function and the caches. The walls never change during a search."""

    def __init__(self, boards, difficulty, round_number, scores=None):
        self.scores = list(scores) if scores else [0] * len(boards)   # each player's score at the start of the turn
        self.difficulty = difficulty if difficulty in DIFFICULTY else "medium"
        self.config = DIFFICULTY[self.difficulty]
        self.num_players = len(boards)
        self.easy = self.difficulty == "easy"
        self.medium = self.difficulty == "medium"
        self.maxn = self.difficulty in ("hard", "evil")
        self.round_number = round_number
        self.rows, self.cols, self.colours = [], [], []   # per player: row masks, column masks, colour masks
        self.row_term = []     # rows with exactly round_number tiles
        self.colour_term = []  # progress towards five of one colour
        self.fill_term = []    # how full the wall is
        for board in boards:
            rows = [sum(1 << c for c in range(5) if board[r][c] != "-") for r in range(5)]
            cols = [sum(1 << r for r in range(5) if board[r][c] != "-") for c in range(5)]
            colours = [sum(1 << r for r in range(5) if board[r][COL[r][k]] != "-") for k in range(5)]
            self.rows.append(rows)
            self.cols.append(cols)
            self.colours.append(colours)
            self.row_term.append(sum(2 * (POP[m] / 5) ** 5 for m in rows if POP[m] == round_number))
            self.colour_term.append(sum(10 * P5[m] for m in colours))
            self.fill_term.append(sum(POP[m] for m in rows) / 25)
        self._full, self._score, self._targets = {}, {}, {}

    # ---- reward (the heuristic score per player; same weights as the original get_reward) ----

    def full(self, i, tw):
        """Does player i have a full wall row once their finished towers are placed?"""
        key = (i, tw)
        result = self._full.get(key)
        if result is None:
            rows = list(self.rows[i])
            for t in range(1, 6):
                if tw[t] & 7 == t:
                    rows[t - 1] |= 1 << COL[t - 1][tw[t] >> 3]
            result = self._full[key] = 31 in rows
        return result

    def player_score(self, i, tw, any_full, bonus):
        """any_full: some player has a full row, so the game ends this round; bonus: Hard/Evil and nobody has a full row."""
        key = (i, tw, any_full, bonus)
        s = self._score.get(key)
        if s is not None:
            return s
        easy, medium = self.easy, self.medium
        rows, cols, colours = list(self.rows[i]), list(self.cols[i]), list(self.colours[i])
        s = 0.0
        unfilled = 0
        real = 0   # points the finished towers really score (scores never drop below 0, so this limits the minus tower)
        for t in range(1, 6):
            v = tw[t]
            n = v & 7
            if not n:
                continue
            k, row = v >> 3, t - 1
            col = COL[row][k]
            if n == t:  # complete tower: its tile goes onto the wall
                rows[row] |= 1 << col
                cols[col] |= 1 << row
                colours[k] |= 1 << row
                gained = tile_score(rows, cols, row, col)
                real += gained
                if easy:
                    gained **= EASY_SCORE_EXPONENT
                elif not any_full:
                    gained += row / 4
                s += gained
            elif not easy and not any_full:  # unfinished tower: prospective score
                unfilled += 1
                old_row, old_col = rows[row], cols[col]
                rows[row] |= 1 << col
                cols[col] |= 1 << row
                prospect = tile_score(rows, cols, row, col)
                if medium:
                    s += prospect * 0.2
                else:
                    prospect += self.row_term[i] + 7 * sum(map(P5.__getitem__, cols))
                    prospect += self.colour_term[i] + self.fill_term[i]
                    s += prospect * 0.25
                rows[row], cols[col] = old_row, old_col
        if medium:
            s -= unfilled
        elif not easy:
            s -= 1.15 * (unfilled ** 1.2)
        for m in cols:
            if bonus:
                s += 7 * P5[m]
            elif m == 31:
                s += 7
        for m in colours:
            if bonus:
                s += 10 * P5[m]
            elif m == 31:
                s += 10
        if tw[0]:
            minus = MINUS_PENALTIES[min(tw[0] - 1, len(MINUS_PENALTIES) - 1)]
            s += max(minus, -(self.scores[i] + real))   # a score can't go below 0: no point fearing more minus than that
        for m in rows:
            if bonus:
                if POP[m] == self.round_number:
                    s += 2 * (POP[m] / 5) ** 5
            elif m == 31:
                s += 2
        if bonus:
            s += sum(POP[m] for m in rows) / 10
        self._score[key] = s
        return s

    def reward(self, towers, holder=-1):
        fulls = [self.full(i, tw) for i, tw in enumerate(towers)]
        ends = any(fulls)  # some player completes a row: the game ends after this round, for everyone
        bonus = self.maxn and not ends
        out = [self.player_score(i, tw, ends, bonus) for i, tw in enumerate(towers)]
        if holder >= 0 and not ends:  # going first is worthless if the game ends after this round
            out[holder] += FIRST_TOKEN_BONUS
        return out

    # ---- moves ----

    def targets(self, p, tw, k, c):
        """Towers player p may put c tiles of colour k in, as (tower, fewest tiles that still nearly fills it);
        tower 0 is the minus tower. Depends only on p's towers, so it is cached."""
        key = (p, tw, k, c)
        result = self._targets.get(key)
        if result is None:
            wall = self.rows[p]
            same = [t for t in range(1, 6) if tw[t] & 7 and tw[t] >> 3 == k and tw[t] & 7 < t]
            # a take that goes in an empty row must be allowed by the wall, and (if a started tower of that colour
            # exists) fill it; the minus tower is only offered when there is no started tower of that colour
            empty = [t for t in range(1, 6) if not tw[t] & 7 and not wall[t - 1] >> COL[t - 1][k] & 1
                     and (not same or c >= t)]
            result = [(t, t // 2) for t in empty] + [(t, (t - (tw[t] & 7)) // 2) for t in same]
            if not same:
                result.append((0, 0))
            result = self._targets[key] = tuple(result)
        return result

    def legal_moves(self, state, p, simulating=False):
        """Moves as (source_idx, colour_idx, tower); source_idx == len(sources) - 1 is the pot."""
        sources, towers = state[0], state[1]
        tw = towers[p]
        last = len(sources) - 1
        first = {}   # intentional branching cut: one move per (colour, count, tower, takes the token), from the first source
        for s, src in enumerate(sources):
            token = s == last and src[ONE] > 0   # a pot take that also takes the first-player token is a different move
            for k in range(5):
                c = src[k]
                if c:
                    for t, need in self.targets(p, tw, k, c):
                        first.setdefault((k, c, t, token), (s, need))
        items = [(s, k, t, c, need) for (k, c, t, _token), (s, need) in first.items()]
        n = self.num_players
        if simulating or (not self.easy and len(items) >= 10 + 5 * n):
            kept = [m for m in items if m[3] >= m[4]]
            if kept:
                items = kept
        if simulating or self.easy or self.medium or len(items) >= 5 + 5 * n:
            kept = [m for m in items if m[2]]
            if kept:
                items = kept
        moves = [m[:3] for m in items]
        if not moves and sources[-1][ONE]:
            moves = [(len(sources) - 1, ONE, 0)]  # only the first-player token is left: forced move into the minus tower
        return moves

    def make_move(self, state, p, move):
        """Return the new state. Everything not touched is shared, not copied."""
        sources, towers, left, holder = state
        s, k, t = move
        mine = list(towers[p])
        last = len(sources) - 1
        pot = sources[last]
        if s == last:
            take = pot[k] if k < ONE else 0
            new_pot = list(pot)
            if pot[ONE]:  # the first-player token always goes to the minus tower
                mine[0] = min(7, mine[0] + 1)
                new_pot[ONE] = 0
                holder = p
                left -= 1
            new_pot[k] = 0
            sources = sources[:last] + (tuple(new_pot),)
        else:
            src = sources[s]
            take = src[k]
            new_pot = [a + b for a, b in zip(pot, src)]  # leftovers go to the pot
            new_pot[k] -= take
            sources = sources[:s] + (ZERO,) + sources[s + 1:last] + (tuple(new_pot),)
        left -= take
        put = 0
        if t:
            have = mine[t] & 7
            put = min(take, t - have)
            if put:
                mine[t] = k << 3 | have + put
        mine[0] = min(7, mine[0] + take - put)  # minus move, or overflow (past 7 slots is discarded)
        return sources, towers[:p] + (tuple(mine),) + towers[p + 1:], left, holder


class Node:
    """A search node. prev_player moved to produce this state; next_player is to move."""
    __slots__ = ("state", "ctx", "prev_player", "next_player", "parent", "move", "children", "visits", "wins",
                 "untried", "_reward")

    def __init__(self, state, prev_player, ctx, parent=None, move=None):
        self.state = state
        self.ctx = ctx
        self.prev_player = prev_player
        self.next_player = (prev_player + 1) % ctx.num_players
        self.parent = parent
        self.move = move
        self.children = []
        self.visits = 0
        self.wins = [0.0] * ctx.num_players if ctx.maxn else 0.0
        self.untried = None
        self._reward = None

    def reward(self):
        if self._reward is None:
            self._reward = self.ctx.reward(self.state[1], self.state[3])
        return self._reward

    def is_fully_expanded(self):
        if self.untried is None:
            self.untried = self.ctx.legal_moves(self.state, self.next_player)
        return not self.untried


class MCTS:
    def __init__(self, ctx):
        self.ctx = ctx
        self.c = ctx.config["c_param"]

    def select(self, node):
        c, maxn = self.c, self.ctx.maxn
        while node.children and node.is_fully_expanded():
            log_visits = math.log(node.visits + 1)  # same for every child, so once per step
            mover = node.next_player  # whoever chooses among these children maximises their own value
            best, best_value = None, -math.inf
            for child in node.children:
                v = child.visits
                if v == 0:
                    best = child
                    break
                value = (child.wins[mover] if maxn else child.wins) / v + c * math.sqrt(log_visits / v)
                if value > best_value:
                    best, best_value = child, value
            node = best
        return node

    def expand(self, node):
        untried = node.untried
        i = random.randrange(len(untried))
        untried[i], untried[-1] = untried[-1], untried[i]
        move = untried.pop()
        ctx = self.ctx
        child = Node(ctx.make_move(node.state, node.next_player, move), node.next_player, ctx, parent=node, move=move)
        node.children.append(child)
        return child

    def rollout_step(self, state, player):
        """One rollout move: uniformly random, or (greedy_temp) a softmax pick among a few scored candidates."""
        ctx = self.ctx
        moves = ctx.legal_moves(state, player, simulating=True)
        temp = ctx.config["greedy_temp"]
        if not temp:
            return ctx.make_move(state, player, random.choice(moves))
        if len(moves) > GREEDY_SAMPLES:
            moves = random.sample(moves, GREEDY_SAMPLES)
        options = [ctx.make_move(state, player, m) for m in moves]
        scores = [ctx.reward(o[1], o[3])[player] for o in options]
        top = max(scores)
        return random.choices(options, [math.exp((x - top) / temp) for x in scores])[0]

    def simulate(self, node, cpu_idx, existing_scores):
        """Value of node from the CPU's perspective (no sign flip anywhere in this search)."""
        ctx = self.ctx
        config = ctx.config
        certain = node.reward()
        if ctx.easy:
            return certain[cpu_idx] - existing_scores[cpu_idx]

        state, player = node.state, node.next_player
        moves_made = 0
        while state[2] and moves_made < config["rollout_moves"]:
            moves_made += 1
            state = self.rollout_step(state, player)
            player = (player + 1) % ctx.num_players
        potential = ctx.reward(state[1], state[3])
        # a rollout that played the round out is the real end-of-round result, so it is not discounted;
        # one cut short by rollout_moves counts for less the fewer moves it looked ahead
        scale = 1.0 if not state[2] else (6 - moves_made) / 6
        weight = config["potential_weight"]
        rewards = [certain[i] + (potential[i] - certain[i]) * scale * weight - existing_scores[i]
                   for i in range(len(certain))]
        if ctx.maxn:  # hard/evil: return every player's reward, each tree node maximises its mover's
            if ctx.difficulty == "evil":  # CPUs share their team average; the human (player 0) plays for themselves
                team = sum(rewards[1:]) / (len(rewards) - 1)
                rewards = [rewards[0]] + [team] * (len(rewards) - 1)
            w, n = config["opponent_weight"], len(rewards)
            total = sum(rewards)  # each player's value is relative to the others
            return [r - w * (total - r) / (n - 1) for r in rewards]
        own = rewards[cpu_idx]
        others = [rewards[i] for i in range(len(rewards)) if i != cpu_idx]  # medium
        return own - (sum(others) / len(others)) * config["opponent_weight"]

    def backpropagate(self, node, value):
        if self.ctx.maxn:
            while node is not None:
                node.visits += 1
                wins = node.wins
                for i, v in enumerate(value):
                    wins[i] += v
                node = node.parent
        else:
            while node is not None:
                node.visits += 1
                node.wins += value
                node = node.parent

    def best_child(self, node):
        if not node.children:
            raise ValueError("No children to select the best move from.")
        return max(node.children, key=lambda child: child.visits)


class CpuTurn:
    """One CPU decision: build the root, call run() each frame, read best_move() when done."""

    def __init__(self, state, prev_player, cpu_idx, difficulty, round_number):
        self.cpu_idx = cpu_idx
        self.ctx = SearchContext(state["Gameboards"], difficulty, round_number, state.get("Scores"))
        self.mcts = MCTS(self.ctx)
        self.root = Node(compact_state(state), prev_player, self.ctx)
        self.existing_scores = self.root.reward()
        self.visit_limit = self.ctx.config["visits"]

    @property
    def visits(self):
        return self.root.visits

    def step(self, n_iters=1):
        for _ in range(n_iters):
            node = self.mcts.select(self.root)
            if not node.is_fully_expanded():
                node = self.mcts.expand(node)
            reward = self.mcts.simulate(node, self.cpu_idx, self.existing_scores)
            self.mcts.backpropagate(node, reward)

    def run(self, seconds):
        """Search for `seconds` (or until the visit cap, Easy/Medium); the clock is checked every few iterations."""
        end = time.perf_counter() + seconds
        while time.perf_counter() < end and not (self.visit_limit and self.visits >= self.visit_limit):
            self.step(4)

    def best_move(self):
        if not self.root.children:
            self.step()  # no time to search at all (a huge frame): one iteration still gives a legal move
        children = self.root.children
        share = self.ctx.config["top_share"]
        if share and len(children) > 1:
            # rank by mean value (visits are near-uniform at high c, so they say little about quality)
            visited = [c for c in children if c.visits] or children
            scored = [(c.wins / max(c.visits, 1), c) for c in visited]
            best = max(s for s, _ in scored)
            worst = min(s for s, _ in scored)
            cutoff = best - share * (best - worst)   # top `share` of the score spread
            pool = [c for s, c in scored if s >= cutoff]  # always contains the best move
            move = random.choice(pool).move
        else:
            move = self.mcts.best_child(self.root).move
        source_idx, colour, tower_cat = move
        return source_idx, ALL_COLOURS[colour], tower_cat


# ------------------------------------------------------
# --------------- SINGLE PLAYER PAGE -------------------
# ------------------------------------------------------

class SinglePlayer(SeatedGame):
    def __init__(self):
        self.cpu_wait = 0.0         # seconds the current CPU turn has been playable (paused during animations/popups)
        self.cpu_turn = None
        self.cpu_progress = 0.0     # 0..1 of THINK_SECONDS used
        super().__init__(type="single_player", player_names=["You"] + [f"CPU {i + 1}" for i in range(3)])

    # ---- status line and CPU countdown bar (CPU turns only; both live in SeatedGame) ----

    def _update_ui(self):
        busy = (self.animating or self.new_round_popup.visible or self.scoring or self.scoring_end_game
                or self.end_game_popup.visible)
        if busy:
            message = ""
        elif self.current_player_idx == 1:
            message = "Your turn"
        elif self.cpu_turn is not None:
            message = f"{self.player_names[self.current_player_idx - 1]} is thinking..."
        else:
            message = ""
        self._set_status(message)
        self._set_bar(1 - min(1.0, self.cpu_progress) if self.cpu_turn is not None and not busy else None)

    # ---- turn flow hooks (the rest come from SeatedGame) ----

    def can_interact(self):
        return self.current_player_idx == 1

    def start_next_turn(self):
        if self.current_player_idx == 1:
            return
        n = len(self.game_boards)
        cpu_idx = self.current_player_idx - 1
        state = make_nice_state(self.game_boards, self.factories, self.pot)
        self.cpu_turn = CpuTurn(state, (cpu_idx - 1) % n, cpu_idx, game_state.difficulty, self.round_number)
        self.cpu_wait = 0.0
        self.cpu_progress = 0.0

    def begin_next_round(self):
        super().begin_next_round()
        self.start_next_turn()

    # ---- CPU ----

    def update(self, dt):
        if not self.is_idle():
            self.cpu_wait = 0.0  # the CPU's clock starts once the table is still
        else:
            self.cpu_wait += dt
            turn = self.cpu_turn
            if turn is not None:
                self.cpu_progress = min(1.0, self.cpu_wait / THINK_SECONDS)
                if self.cpu_wait >= THINK_SECONDS:
                    self.cpu_turn = None
                    self.play_cpu_move(turn.best_move())
                else:
                    turn.run(SLICE_SECONDS)

        self._update_ui()
        super().update(dt)

    def play_cpu_move(self, move):
        source_idx, colour, tower_idx = move
        source = self.pot if source_idx == len(self.factories) else self.factories[source_idx]
        board = next(g for g in self.game_boards if g.idx == self.current_player_idx)
        self.execute_move(source, colour, board.towers[tower_idx], board)