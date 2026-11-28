"""multiplayer3.py - local and online multiplayer for AzuGo.

Needs NO changes to globals3.py: everything is done by subclassing. Online networking lives in a separate
module, online3.py.

Public API:
  register_multiplayer_scenes()  - call once from main.py (registers every scene below)
  MultiPlayer()        - GamePage("multiplayer"), local hot-seat game; registered "once" as "multiplayer"
  MultiplayerMode()    - [Local] [Online] hub                                  -> scene "multiplayer_mode"
  OnlineMenu()         - name box + [Create room] [Join room] [Random game]    -> scene "online_menu"
  OnlineJoin()         - room code entry                                       -> scene "online_join"
  OnlineLobby()        - code, 4 seat rows, countdown / Start button            -> scene "online_lobby"
  OnlineGame()         - SeatedGame("online"); registered "once" as "online_game"
  OnlineLeavePopup()   - confirm-leave / left-notice popup (lives in OnlineGame.popups)
  SeededRng(seed)      - tiny deterministic generator (identical on every phone)

Turn timer: every turn has TURN_SECONDS. A bar under the status text shrinks left to right. At 0 the player's
own phone plays the timeout move; if they never do (offline), every other phone writes the same move for them
HELPER_GRACE seconds later. A player silent for DISCONNECT_SECONDS counts as having left (popup).
The timeout move is deterministic (canonical move order + SeededRng from the room seed and move number) so every phone computes the identical move and the create-only move log keeps one winner.

Online game model (shared seed + move log): every phone runs the real game. Seat n is board n, your own board
is always at position 1 (bottom), tile draws use SeededRng, and only moves (seq, seat, f, c, t) travel
through the network. Remote moves are queued and applied through execute_move only when the local game is idle.

Rooms are always created with capacity 4. A one-time `start` record fixes the final size (2-4) and the
session translates real seat numbers to contiguous 1..k for the game.

What this file expects from online3.py (module-level `online.session`, an object with):
  attributes: code, seat, players, seed, seats {seat: name}, connected,
              started, found, is_host, can_start, seconds_left
  create_room(name)  join_room(code, name)  quick_match(name)  leave()  rematch(name)  is_random
  send_chat(index)
  start_game()  send_move(seq, f, c, t, seat=None)  resume()  poll_events() -> list of dicts
  events: "searching" | "joined" {code} | "seats" | "started" {players, seats} | "noplayers"
          | "error" {message} | "left" {seat} | "presence" {seat} | "move" {seq, seat, f, c, t}
          | "chat" {seat, i}
  CODE_ALPHABET, CAPACITY and normalise_code(text) are taken from online3.

Art: local_play, online_play, create_room, join_room, random_game, start_game
(each with a _clicked version). If a PNG pair is missing, a text label drawn on a tile image is used instead.

Uses from globals3: GamePage, Page, Popup, SeatedGame, UIText, UITextInput, TILE_COLOURS,
  art_button, back_button, corner_ratio, end_game_menu, game_state, hide, register_scene, show, switch_scene
"""

import string
import time
import zlib
import logging
import pygame

from globals3 import (IS_ANDROID, GamePage, Page, Popup, SeatedGame, UIText, UITextInput, TILE_COLOURS,
                      TextPlateButton, art_button, back_button, create_octagon_mask, end_game_menu, game_state, hide,
                      register_scene, resources, set_clipboard_text, show, switch_scene, log_once)

import online3 as online

NAME_CHARS = string.ascii_letters + string.digits
NAME_LENGTH = 12
OFFLINE_SECONDS = 20       # silent this long: the status line says the player seems offline
DISCONNECT_SECONDS = 60    # silent this long: counts as having left (the 'Player left' popup)
RECONNECT_SECONDS = 35     # silent this long: ask the server for their real heartbeat once before giving up on them
LOBBY_START_DELAY = 1.0
SETTLE_STEPS = 80
TURN_SECONDS = 30         # time limit per turn
HELPER_GRACE = 3          # other phones play the timeout move this long after the limit if the player never does
MAX_RESYNCS = 3           # automatic resyncs at the same move before each further one waits RESYNC_DELAY
CHAT_MESSAGES = ["Nice move!", "Thanks!", "Sorry!", "Gotcha!", "Nooooo!", "Whoops..."]  # two per row
CHAT_SECONDS = 3.0        # how long a speech bubble stays up
CHAT_COOLDOWN = 0.1       # seconds before you can chat again
CHAT_CUT = 0.16            # corner cut of the chat octagons, as a fraction of their height
CHAT_BUTTON_POS = {True: (0.46, 0.9), False: (0.88, 0.51)}  # bottom right of the factories (landscape, portrait)
COUNT_REFRESH = 30        # seconds between "players online" refreshes on the online menu
RESYNC_DELAY = 5          # seconds between resyncs once a move keeps failing (a broken log): never gives up

FALLBACK_PACKAGE = "com.dwgame.azugouk"  # desktop has no package name to read
def play_store_url():
    package = FALLBACK_PACKAGE
    if IS_ANDROID:
        try:
            from jnius import autoclass
            package = autoclass("org.kivy.android.PythonActivity").mActivity.getPackageName()
        except Exception:  # noqa: BLE001 - link to the fallback rather than crash
            log_once("could not read the package name")
    return f"https://play.google.com/store/apps/details?id={package}"

# events that arrive while the lobby is showing but belong to the game
_held_events = []


normalise_code = online.normalise_code


def clean_name(text):
    name = "".join(ch for ch in text if ch in NAME_CHARS)[:NAME_LENGTH]
    return name or "Player"


def load_online_name():
    return clean_name(game_state.online_name)


def save_online_name(name):
    game_state.online_name = name
    game_state.save()


def share_text(code, title="Share room code"):
    message = f"Join my AzuGo room! Room Code: {code}\nDownload AzuGo: {play_store_url()}"
    if not IS_ANDROID:
        return set_clipboard_text(message)  # laptop: copy to the clipboard instead
    try:
        from jnius import autoclass
        Intent = autoclass("android.content.Intent")
        String = autoclass("java.lang.String")
        activity = autoclass("org.kivy.android.PythonActivity").mActivity
        intent = Intent(Intent.ACTION_SEND)
        intent.setType("text/plain")
        intent.putExtra(Intent.EXTRA_TEXT, String(message))
        activity.startActivity(Intent.createChooser(intent, String(title)))
        return True
    except Exception:
        logging.getLogger("azugo").exception("share_text() failed")
        return False


class Flow:
    """What the player chose in the online menus."""
    kind = "create"   # "create" | "join" | "random"
    name = "Player"
    fail_at = -1      # move_count of the last out-of-sync...
    fails = 0         # ...and how many times in a row it hit that same move


def abandon_online_game():
    """Leave and forget any online game that is still being kept alive (safety net when starting a new flow)."""
    Flow.fail_at, Flow.fails = -1, 0
    _held_events.clear()  # stale events from an earlier room must not reach the next game
    scene = game_state.scenes.pop("online_game", None)
    if scene is not None and not scene.finished:
        online.session.leave()


def seed_to_int(seed):
    try:
        return int(seed) & 0xFFFFFFFF
    except (TypeError, ValueError):
        return zlib.crc32(str(seed).encode())


class SeededRng:
    """mulberry32: the same sequence on every phone, whatever the Python build."""

    def __init__(self, seed):
        self.state = seed & 0xFFFFFFFF

    def next_u32(self):
        self.state = (self.state + 0x6D2B79F5) & 0xFFFFFFFF
        z = self.state
        z = ((z ^ (z >> 15)) * (z | 1)) & 0xFFFFFFFF
        z ^= (z + (((z ^ (z >> 7)) * (z | 61)) & 0xFFFFFFFF)) & 0xFFFFFFFF
        return (z ^ (z >> 14)) & 0xFFFFFFFF

    def randrange(self, n):
        return self.next_u32() % n


# =====================================================================
# LOCAL GAME
# =====================================================================

class MultiPlayer(GamePage):
    """Local hot-seat game: after every move the boards rotate so the next player's is at position 1."""

    def __init__(self):
        super().__init__(type="multiplayer")

    def start_next_turn(self):
        self.start_rotating_game_boards()

    def can_interact(self):
        return not self.game_boards_rotating and not any(b.animating for b in self.game_boards)


# =====================================================================
# MENUS
# =====================================================================

class MultiplayerMode(Page):
    """[Local] [Online] hub. An online game can no longer be left running in the background, so there is
    no Resume / Leave Game pair here anymore - just Local and Online."""

    def build(self):
        (sw, sh) = game_state.screen_dimensions
        land = game_state.landscape
        self.texts.clear()
        self.texts.append(UIText("Multiplayer", (0.5, 0.25), 0.12 if land else 0.11))
        self.buttons.clear()
        size = 0.26
        if land:
            local_pos, online_pos = (0.35, 0.6), (0.65, 0.6)
        else:
            local_pos, online_pos = (0.5, 0.5), (0.5, 0.7)
        self.buttons.append(art_button("local_play", "Local", "green_tile.png", local_pos, size,
                                       lambda: switch_scene("multiplayer_continue_game")))
        self.buttons.append(art_button("online_play", "Online", "blue_tile.png", online_pos, size,
                                       lambda: switch_scene("online_menu")))
        self.buttons.append(back_button(sw, sh, lambda: switch_scene("menu")))
        super().build()


class OnlineMenu(Page):
    def __init__(self):
        self.name_box = None
        self.count_text = None
        self.count_timer = 0.0     # refresh at once on opening
        self.shown_count = None
        super().__init__()

    @staticmethod
    def count_message():
        session = online.session
        n = session.players_online
        return "Finding online players..." if n is None else f"{n} other player{'s' if n != 1 else ''} online"

    def update(self, dt):
        super().update(dt)
        session = online.session
        session.touch_menu()
        self.count_timer -= dt
        if self.count_timer <= 0:
            self.count_timer = COUNT_REFRESH
            session.refresh_players_online()
        n = session.players_online
        if n != self.shown_count:
            self.shown_count = n
            game_state.mark_dirty(self.count_text.rect.inflate(20, 10))
            self.count_text.set_message(self.count_message())
            game_state.mark_dirty(self.count_text.rect.inflate(20, 10))

    def build(self):
        (sw, sh) = game_state.screen_dimensions
        land = game_state.landscape
        self.texts.clear()
        self.texts.append(UIText("Play Online", (0.5, 0.15 if land else 0.2), 0.12 if land else 0.11))
        self.texts.append(UIText("Your name", (0.5, 0.25 if land else 0.28), 0.06))
        self.count_text = UIText(self.count_message(), (0.75, 0.88) if land else (0.5, 0.8), 0.06)
        self.texts.append(self.count_text)
        rect = (0.3, 0.3, 0.4, 0.11) if land else (0.15, 0.31, 0.7, 0.085)
        if self.name_box is None:
            self.name_box = UITextInput(rect, game_state.player_cols[0], load_online_name(), NAME_LENGTH, NAME_CHARS)
            self.text_inputs = [self.name_box]
        else:
            self.name_box.ratio_rect = rect
        self.buttons.clear()
        size = 0.24 if land else 0.25
        positions = [(0.25, 0.68), (0.5, 0.68), (0.75, 0.68)] if land else [(0.26, 0.52), (0.74, 0.52), (0.5, 0.7)]
        self.buttons.append(art_button("create_room", "Create Room", "green_tile.png", positions[0], size,
                                       lambda: self.go("create")))
        self.buttons.append(art_button("join_room", "Join Room", "blue_tile.png", positions[1], size,
                                       lambda: self.go("join")))
        self.buttons.append(art_button("random_game", "Random Game", "purple_tile.png", positions[2], size,
                                       lambda: self.go("random")))
        self.buttons.append(back_button(sw, sh, lambda: switch_scene("multiplayer_mode")))
        super().build()

    def handle_event(self, event):
        was_active = self.name_box.active
        super().handle_event(event)
        if was_active and not self.name_box.active:  # tapped away, or pressed Enter
            save_online_name(clean_name(self.name_box.value))

    def go(self, kind):
        session = online.session
        Flow.name = clean_name(self.name_box.value)
        Flow.kind = kind
        save_online_name(Flow.name)
        abandon_online_game()  # safety net: drop any leftover online game before starting a new flow
        if kind == "create":
            session.create_room(Flow.name)
            switch_scene("online_lobby")
        elif kind == "random":
            session.quick_match(Flow.name)
            switch_scene("online_lobby")
        else:  # join
            switch_scene("online_join")


class OnlineJoin(Page):
    def __init__(self):
        self.code_box = None
        self.status = None
        super().__init__()

    def build(self):
        (sw, sh) = game_state.screen_dimensions
        land = game_state.landscape
        self.texts.clear()
        self.texts.append(UIText("Enter Room Code", (0.5, 0.2), 0.12 if land else 0.1))
        self.status = UIText(" ", (0.5, 0.53), 0.06)
        self.texts.append(self.status)
        rect = (0.3, 0.37, 0.4, 0.15) if land else (0.15, 0.4, 0.7, 0.085)
        if self.code_box is None:
            self.code_box = UITextInput(rect, game_state.player_cols[0], "Tap to type", online.CODE_LENGTH, online.CODE_ALPHABET,
                                    upper=True, initial_is_value=False)
            self.text_inputs = [self.code_box]
        else:
            self.code_box.ratio_rect = rect
        self.buttons.clear()
        self.buttons.append(art_button("join_room", "Join Room", "blue_tile.png",
                                       (0.5, 0.8) if land else (0.5, 0.65), 0.22, self.join))
        self.buttons.append(back_button(sw, sh, lambda: switch_scene("online_menu")))
        super().build()

    def update(self, dt):
        super().update(dt)
        online.session.touch_menu()  # typing a room code still counts as being online

    def set_status(self, message):
        self.status.set_message(message)
        game_state.mark_dirty()

    def join(self):
        code = normalise_code(self.code_box.value)
        if len(code) != online.CODE_LENGTH:
            self.set_status(f"Codes have {online.CODE_LENGTH} characters")
            return
        abandon_online_game()
        Flow.kind = "join"
        online.session.join_room(code, Flow.name)
        switch_scene("online_lobby")


class OnlineLobby(Page):
    """4 seat rows, a 'N players' line, a countdown for random games, the code for private rooms,
    and the host-only Start Game button. Starts the game on session.started; shows Search again / Main menu
    on noplayers."""

    def __init__(self):
        self.note = ""            # error message
        self.failed = False       # nothing more to wait for (e.g. room not found)
        self.no_players = False   # noplayers received
        self.last_seen = {}       # seat -> time.monotonic() of last presence event
        self.view_key = None
        self.ready_timer = 0
        self.seat_rows = []
        super().__init__()

    # ---- helpers ----

    def rows(self):
        return online.session.lobby  # [(real seat, name, is me)] in join order

    def connected(self, seat):
        session = online.session
        if seat == session.seat:
            return True
        seen = self.last_seen.get(seat)
        return seen is None or time.monotonic() - seen < 30

    # ---- layout ----

    def build(self, change_angles=True):
        (sw, sh) = game_state.screen_dimensions
        land = game_state.landscape
        self.create_texts(land)
        self.create_buttons(sw, sh, land, change_angles)
        super().build()

    def create_texts(self, land):
        session = online.session
        code = session.code
        rows = self.rows()
        self.texts.clear()
        self.seat_rows = []
        if self.no_players:
            self.texts.append(UIText("No players found", (0.5, 0.3), 0.1 if land else 0.09))
            return
        searching = Flow.kind == "random" and not code
        if searching:
            self.texts.append(UIText("Searching...", (0.5, 0.13 if land else 0.2), 0.1 if land else 0.09))
        else:
            self.texts.append(UIText("Room Code", (0.5, 0.13 if land else 0.2), 0.1 if land else 0.09))
        if code:
            if not session.is_random:
                self.code_text = UIText(code, (0.38, 0.26 if land else 0.3), 0.18 if land else 0.15)
            else:
                self.code_text = UIText(code, (0.5, 0.26 if land else 0.3), 0.18 if land else 0.15)
            self.texts.append(self.code_text)
        # status line: "N players" + countdown for random games
        if self.note:
            status = self.note
        else:
            n_seated = len(rows)
            status = f"{n_seated} player{'s' if n_seated != 1 else ''}"
            if Flow.kind == "random":
                secs = session.seconds_left
                status += f"  -  {secs}s to game start"
        self.texts.append(UIText(status, (0.5, 0.4 if land else 0.42), 0.07 if land else 0.06))
        # 4 seat rows (capacity is always 4)
        y0, step, size = (0.5, 0.09, 0.065) if land else (0.52, 0.07, 0.06)
        for n in range(online.CAPACITY):  # players slide up when someone before them leaves; newcomers go last
            seat, name, me = rows[n] if n < len(rows) else (None, None, False)
            line = f"{n + 1}. " + (f"{name}{' (you)' if me else ''}" if name else "waiting...")
            text = UIText(line, (0.5, y0 + n * step), size)
            self.texts.append(text)
            self.seat_rows.append((text, seat, bool(name)))

    def create_buttons(self, sw, sh, land, change_angles=True):
        # change_angles=False (used by update() on a countdown tick) keeps the existing
        # button angles so the back button doesn't spin every second. Same pattern as
        # Settings.build(change_angles=False).
        session = online.session
        angle_for = self.angle_picker(change_angles, 12)
        self.buttons.clear()
        if self.no_players:
            self.buttons.append(TextPlateButton("Search again", (0.35, 0.55) if land else (0.5, 0.45), 0.26, callback=self.search_again,
                                                plate="purple_tile.png", text_size=0.28, line_spacing=0.9))
            self.buttons.append(TextPlateButton("Main Menu", (0.65, 0.55) if land else (0.5, 0.65), 0.26, callback=self.to_menu,
                                                plate="previous.png", text_size=0.28, line_spacing=0.9))
        else:
            self.buttons.append(back_button(sw, sh, self.leave, angle=angle_for(0)))
            code = session.code
            if code and not session.is_random:# and IS_ANDROID:
                r = self.code_text.rect
                size = 0.12 if land else 0.17
                half = game_state.unit*size/2
                pos = ((r.right + half + game_state.unit*0.09)/sw, r.centery/sh)
                self.buttons.append(TextPlateButton("Share Code", pos, size, callback=lambda: share_text(code),
                                                    plate="blue_tile.png", text_size=0.35, line_spacing=0.8))
            if session.can_start:
                self.buttons.append(art_button("start_game", "Start Game", "green_tile.png",
                                               (0.5, 0.85), 0.2, self.start_game, angle=angle_for(1)))


    def draw_overlay(self, surface):
        radius = max(4, int(game_state.unit * 0.02))
        for text, seat, taken in self.seat_rows:
            centre = (text.rect.left - radius * 2, text.rect.centery)
            if taken and self.connected(seat):
                pygame.draw.circle(surface, (60, 200, 80), centre, radius)
            else:
                pygame.draw.circle(surface, (150, 150, 150), centre, radius, 2)

    # ---- actions ----

    def leave(self):
        online.session.leave()  # also cancels a random search
        switch_scene("online_menu")

    def to_menu(self):
        online.session.leave()  # drop any room or search still alive behind the "No players" screen
        switch_scene("menu")

    def on_back(self):
        # Android back key / ESC: leave the search (same as the back button)
        self.leave()

    def search_again(self):
        session = online.session
        self.no_players = False
        self.note = ""
        self.failed = False
        self.view_key = None
        Flow.kind = "random"
        session.quick_match(Flow.name)

    def start_game(self):
        online.session.start_game()

    def start_scene(self):
        game_state.scenes.pop("online_game", None)
        switch_scene("online_game")

    # ---- frame ----

    def update(self, dt):
        super().update(dt)
        session = online.session
        for ev in session.poll_events():
            kind = ev.get("type")
            if kind in ("move", "left", "presence"):
                _held_events.append(ev)
                if kind == "presence":
                    self.last_seen[int(ev["seat"])] = time.monotonic()
            elif kind == "noplayers":
                self.no_players = True
            elif kind == "error":
                self.note, self.failed = str(ev.get("message", "Connection problem")), True
            elif kind == "searching":
                self.note = ""
                self.no_players = False
        # start the game once the session says the start record is written and we're in it
        if (not self.failed and not self.no_players
                and session.started and session.found):
            self.ready_timer += dt
            if self.ready_timer >= LOBBY_START_DELAY:
                self.start_scene()
        # rebuild when the view changes (including the countdown ticking down).
        # change_angles=False keeps the existing button angles so the back button
        # doesn't spin every second. On the very first build self.buttons is empty,
        # so angles is [] and every button gets a fresh random angle (same as True).
        key = (session.code, self.note, self.no_players, self.failed,
               session.seconds_left,
               tuple(self.rows()),
               session.can_start,
               session.started)
        if key != self.view_key:
            self.view_key = key
            self.build(change_angles=False)


# =====================================================================
# ONLINE GAME
# =====================================================================

def octagon_surface(size, fill, border_colour, border_ratio, cut):
    """A filled octagon with an even border, built the way the text inputs are (outer octagon in the border
    colour, inner octagon in the fill). Extreme points are size - 1 because polygon edges are inclusive."""
    w, h = size
    border = border_ratio*min(w,h)
    image = pygame.Surface(size, pygame.SRCALPHA)
    pygame.draw.polygon(image, border_colour, create_octagon_mask((0, 0, w - 1, h - 1), cut + border // 2))
    pygame.draw.polygon(image, fill, create_octagon_mask((border, border, w - 1 - 2 * border, h - 1 - 2 * border), cut))
    return image


class ChatOption:
    """One quick-chat choice: a thin, long octagon with the phrase on it."""

    def __init__(self, index, message):
        self.index, self.message = index, message
        self.rect = pygame.Rect(0, 0, 0, 0)
        self.pressed = False
        self.images = []

    def build(self, rect):
        self.rect = rect
        cut = max(2, int(rect.height * CHAT_CUT))
        label = resources.font(max(8, int(rect.height * 0.62))).render(self.message, True, (30, 30, 30))
        self.images = []
        for fill in ((255, 244, 214), (225, 205, 160)):  # normal, pressed
            image = octagon_surface(rect.size, fill, pygame.Color(game_state.border_col), 0.1, cut)
            image.blit(label, label.get_rect(center=image.get_rect().center))
            self.images.append(image)

    def draw(self, surface):
        surface.blit(self.images[self.pressed], self.rect.topleft)


class ChatPanel:
    """The six ChatOptions in two columns, opened beside the Chat button. A tap on an option sends it; a tap
    anywhere else (except the Chat button, which toggles) closes the panel."""

    def __init__(self, game):
        self.game = game
        self.visible = False
        self.rect = pygame.Rect(0, 0, 0, 0)
        self.options = [ChatOption(i, message) for i, message in enumerate(CHAT_MESSAGES)]

    def build(self, anchor):
        sw, sh = game_state.screen_dimensions
        unit = game_state.unit
        w, h, gap = int(unit * 0.3), int(unit * 0.07), int(unit * 0.01)
        total_w, total_h = 2 * w + gap, 3 * h + 2 * gap
        left = max(gap, anchor.left - gap - total_w)
        top = max(gap, min(anchor.centery - total_h // 2, sh - gap - total_h))
        self.rect = pygame.Rect(left, top, total_w, total_h)
        for i, option in enumerate(self.options):
            row, col = divmod(i, 2)
            option.build(pygame.Rect(left + col * (w + gap), top + row * (h + gap), w, h))

    def option_at(self, pos):
        return next((o for o in self.options if o.rect.collidepoint(pos)), None)

    def handle_event(self, event):
        pos = event.scaled_pos
        if event.type in (pygame.MOUSEBUTTONDOWN, pygame.FINGERDOWN):
            hit = self.option_at(pos)
            if hit is not None:
                hit.pressed = True
                game_state.mark_dirty(hit.rect)
            elif not self.game.chat_button.rect.collidepoint(pos):
                hide(self)
        elif event.type in (pygame.MOUSEBUTTONUP, pygame.FINGERUP):
            for option in self.options:
                was_pressed, option.pressed = option.pressed, False
                if was_pressed:
                    game_state.mark_dirty(option.rect)
                    if option.rect.collidepoint(pos):
                        hide(self)
                        self.game.send_chat(option.index)

    def draw(self, surface):
        for option in self.options:
            option.draw(surface)


class ChatBubble:
    """White speech bubble with the sender's colour as its border, above their board."""

    def __init__(self, board, message):
        self.board, self.message, self.age = board, message, 0.0
        self.rect = pygame.Rect(0, 0, 0, 0)
        self.build()

    def build(self):
        sw, sh = game_state.screen_dimensions
        unit = game_state.unit
        label = resources.font(max(8, int(unit * 0.045))).render(self.message, True, (30, 30, 30))
        pad, border, tail = int(unit * 0.02), max(2, int(unit * 0.007)), int(unit * 0.025)
        w, h = label.get_width() + pad * 2, label.get_height() + pad
        cut = max(2, int(h * CHAT_CUT))
        colour = pygame.Color(game_state.player_cols[self.board.idx - 1])
        name = self.board.texts[0].rect
        left = max(0, min(self.board.rect.left, sw - w))   # left side lines up with the board
        mid = max(cut + tail + border, min(name.centerx - left, w - 1 - cut - tail - border))  # tail points at the name
        W, H, k = w - 1, h - 1, tail   # extreme coordinates (polygon edges are inclusive); k = tail height
        length = (tail * tail + k * k) ** 0.5
        # outer outline: octagon with the tail built into its bottom edge
        outer = create_octagon_mask((0, 0, W, H), cut + border // 2)
        outer = outer[:5] + [(mid + tail, H), (mid, H + k), (mid - tail, H)] + outer[5:]
        # inner outline: the same shape moved in by the border width, so the border is even all round
        inner = create_octagon_mask((border, border, W - 2 * border, H - 2 * border), cut)
        p0x, p0y = mid + tail - border * k / length, H - border * tail / length   # right tail edge, moved in
        base_x = p0x - tail * (H - border - p0y) / k                              # where it meets the inner bottom
        apex_y = p0y + k * (p0x - mid) / tail                                     # where both edges meet
        inner = inner[:5] + [(base_x, H - border), (mid, apex_y), (2 * mid - base_x, H - border)] + inner[5:]
        image = pygame.Surface((w, h + tail), pygame.SRCALPHA)
        pygame.draw.polygon(image, colour, outer)
        pygame.draw.polygon(image, (255, 255, 255), inner)
        image.blit(label, label.get_rect(center=(w // 2, h // 2)))
        self.image = image
        self.rect = pygame.Rect(left, max(0, name.top - image.get_height()), w, image.get_height())

    def draw(self, surface):
        surface.blit(self.image, self.rect.topleft)


class OnlineLeavePopup(Popup):
    """Confirm-leave / player-left popup with its own text (not derived from EndGamePopup).

    mode "confirm": "Leave game?" with Leave and Stay buttons.
    mode "left":    "<Name> left the game" with a single Main menu button.
    """

    def __init__(self, parent):
        self.mode = "confirm"
        self.leaver_name = ""
        super().__init__(parent, 3)
        self.build()

    def set_confirm(self):
        self.mode = "confirm"
        self.build()   # always rebuild: picks up a light/dark change made in Settings

    def set_left_notice(self, name):
        self.mode = "left"
        self.leaver_name = name
        self.build()

    def _content(self):
        if self.mode == "confirm":
            return "Leave game?", ["This will end the game", "for everyone."]
        return "Player left", [f"{self.leaver_name} left the game", ""]

    def build(self):
        (sw, sh) = game_state.screen_dimensions
        land = game_state.landscape
        pos = self.parent.popup_coords[self.idx - 1]
        width = sw * 0.4 if land else sw * 0.85
        height = sh * 0.6 if land else sh * 0.3
        self.pos = pos
        self.original_rect = pygame.Rect(pos[0] - width // 2, pos[1] - height // 2, width, height)
        super().build()               # octagon image + border rect
        self.generate_texts()
        self.create_buttons(sw, sh)

    def generate_texts(self):
        rect = self.original_rect
        title, lines = self._content()
        self.texts.clear()
        items = [(title, 0.1, 0.18)] + list(zip(lines, (0.06, 0.06), (0.38, 0.52)))
        for message, ratio, frac in items:
            self.add_text(message, ratio, rect.y + rect.height * frac)

    def create_buttons(self, sw, sh):
        rect = self.original_rect
        land = game_state.landscape
        size = 0.15 if land else 0.175
        y = (rect.y + rect.height * 0.78) / sh
        cx = rect.centerx / sw
        dx = rect.width * 0.22 / sw
        self.buttons.clear()
        if self.mode == "confirm":
            self.buttons.append(TextPlateButton("Leave", (cx - dx, y), size, callback=self.parent.leave_to_menu,
                                                plate="red_tile.png", text_size=0.3))
            self.buttons.append(TextPlateButton("Stay", (cx + dx, y), size, callback=self.parent.stay,
                                                plate="green_tile.png", text_size=0.32))
        else:
            self.buttons.append(TextPlateButton("Main Menu", (cx, y), size, callback=self.parent.leave_to_menu,
                                                plate="previous.png", text_size=0.28, line_spacing=0.9))


class OnlineGame(SeatedGame):
    def __init__(self):
        session = online.session
        seats = session.seats
        n = int(session.players)
        names = []
        for i in range(1, n + 1):
            name = str(seats.get(i) or f"Player {i}")
            if i == int(session.seat):
                name = "You"
            elif name.lower() == "you":
                name += "_"
            names.append(name)
        self.session = session
        self.is_random = bool(session.is_random)  # random room: Play again searches again
        self.my_seat = int(session.seat)
        self.online_players = n
        self.rng = SeededRng(seed_to_int(session.seed))
        self.move_count = 0                # moves applied so far (local + remote)
        self.remote_queue = {}             # seq -> move event, waiting to be applied
        self.applying_remote = False
        self.finished = False
        self.error = None
        self.left_seats = set()
        self.stale = set()                 # seats whose heartbeat the server confirmed as stale (see check_presence)
        self.check_wait = 0.0              # seconds until the next presence check while someone is silent
        # seconds since each other seat was last heard from (their presence heartbeat arrives about every 10 s)
        self.silent = {seat: 0.0 for seat in range(1, n + 1) if seat != self.my_seat}
        self.resync_wait = 0.0             # seconds until the automatic resync (0 = at once)
        self.applied = {}                  # seq -> (seat, f, colour, tower) of every move applied here
        self._first_update = True          # safety net: force one full redraw on the first frame
        self.leave_popup = None
        self.menu_button = None
        self.turn_key = None               # (round, move_count, seat): a change restarts the turn clock
        self.turn_elapsed = 0.0
        self.auto_sent_key = None          # turn for which I already wrote a timeout move for someone else
        self.chat_button = None
        self.chat_panel = ChatPanel(self)
        self.chat_bubbles = {}             # seat -> ChatBubble
        self.chat_cooldown = 0.0
        super().__init__(type="online", player_names=names)

    # ---- determinism and seating ----

    def draw_tile(self):
        if not self.bag_of_tiles:
            self.refill_bag_of_tiles()
        if not self.bag_of_tiles:
            return None
        colour = self.bag_of_tiles.pop(self.rng.randrange(len(self.bag_of_tiles)))
        self.removed_tiles.append(colour)
        return colour

    def refill_bag_of_tiles(self):
        super().refill_bag_of_tiles()
        self.bag_of_tiles.sort()  # canonical order, whatever order tiles were stored in

    def player_count(self):
        return self.online_players

    def populate(self, new_game=False):
        super().populate(new_game)
        if new_game:
            for board in self.game_boards:  # my board at position 1, others follow in seat order
                board.player_pos = self.position_for(board, self.my_seat)
                board.build()
            self.next_round_starting_game_board = self.game_boards[0]  # seat 1 starts round 1
            self.leave_popup = self.modal = OnlineLeavePopup(self)  # modal: drawn last, blocks the page's events
        if new_game:
            self.new_round_popup.build()

    # ---- layout ----

    def build(self):
        super().build()  # SeatedGame: status line, aligned with the menu and settings buttons in portrait
        for bubble in self.chat_bubbles.values():
            bubble.build()
        self.chat_panel.build(self.chat_button.rect)

    def create_buttons(self, sw, sh):
        super().create_buttons(sw, sh)
        self.menu_button.callback = self.request_leave
        land = game_state.landscape
        self.chat_button = TextPlateButton("Chat", CHAT_BUTTON_POS[land], 0.12 if land else 0.15,
                                           callback=self.toggle_chat, visible=self.menu_button.visible, text_size=0.35)
        # not in self.buttons: those are drawn after the popups, and chat must sit underneath them
        # (drawn in draw_overlay, events routed in handle_world_event)

    # ---- quick chat ----

    def handle_world_event(self, event):
        self.chat_button.handle_event(event)
        if self.chat_panel.visible:  # the open panel takes every tap
            if event.scaled_pos is not None:
                self.chat_panel.handle_event(event)
            return
        super().handle_world_event(event)

    def toggle_chat(self):
        if self.chat_panel.visible:
            hide(self.chat_panel)
        elif self.chat_cooldown <= 0 and not self.finished:
            show(self.chat_panel)

    def send_chat(self, index):
        self.chat_cooldown = CHAT_COOLDOWN
        self.session.send_chat(index)
        self._show_chat(self.my_seat, index)

    def _show_chat(self, seat, index):
        board = next((g for g in self.game_boards if g.idx == seat), None)
        if board is None or not 0 <= index < len(CHAT_MESSAGES):
            return
        old = self.chat_bubbles.get(seat)
        if old is not None:
            game_state.mark_dirty(old.rect)
        bubble = self.chat_bubbles[seat] = ChatBubble(board, CHAT_MESSAGES[index])
        game_state.mark_dirty(bubble.rect)

    def _update_chat(self, dt):
        self.chat_cooldown = max(0.0, self.chat_cooldown - dt)
        for seat, bubble in list(self.chat_bubbles.items()):
            bubble.age += dt
            if bubble.age >= CHAT_SECONDS:
                del self.chat_bubbles[seat]
                game_state.mark_dirty(bubble.rect)
        if self.finished:  # game over: no more chat
            if self.chat_panel.visible:
                hide(self.chat_panel)
            if self.chat_button.visible:
                hide(self.chat_button)

    # ---- turn flow (the other hooks come from SeatedGame) ----

    def scored_first(self):
        return self.my_seat  # every phone scores its own board first, then goes round in seat order

    def can_interact(self):
        return (self.current_player_idx == self.my_seat and self.error is None and not self.finished
                and not self.left_seats and not self.remote_queue and not self.scoring
                and not self.scoring_end_game and not self.animating and not self.new_round_popup.visible
                and not any(b.move_made for b in self.game_boards))

    # ---- moves ----

    def execute_move(self, source, colour, tower, board):
        """Local moves are published; remote ones (applying_remote) are not sent back."""
        f = len(self.factories) if source is self.pot else self.factories.index(source)
        if not self.applying_remote:
            self.session.send_move(self.move_count + 1, f, colour, tower.idx)
        self.move_count += 1
        self.applied[self.move_count] = (board.idx, f, colour, tower.idx)
        super().execute_move(source, colour, tower, board)

    def _settle(self):
        """Fast-forward animations with big time steps until idle (used when catching up)."""
        for _ in range(SETTLE_STEPS):
            if self.is_idle():
                break
            GamePage.update(self, 1.0)

    def _valid(self, ev):
        try:
            seat, f, colour, t = int(ev["seat"]), int(ev["f"]), ev["c"], int(ev["t"])
        except (KeyError, TypeError, ValueError):
            return False
        if seat != self.current_player_idx or not 0 <= f <= len(self.factories) or not 0 <= t <= 5:
            return False
        if colour not in TILE_COLOURS and colour != "one":  # "one" = forced take of the first-player token
            return False
        source = self.pot if f == len(self.factories) else self.factories[f]
        tiles = [x for x in source.tiles if x.colour == colour]
        board = next((g for g in self.game_boards if g.idx == seat), None)
        return bool(tiles) and board is not None and board.towers[t].can_place(tiles[0])

    def _apply_remote_moves(self):
        ev = self.remote_queue.get(self.move_count + 1)
        if ev is None:
            return
        if len(self.remote_queue) > 1:
            self._settle()
        if not self.is_idle():
            return
        if not self._valid(ev):
            self._fail()
            return
        del self.remote_queue[self.move_count + 1]
        seat = int(ev["seat"])
        board = next(g for g in self.game_boards if g.idx == seat)
        f = int(ev["f"])
        source = self.pot if f == len(self.factories) else self.factories[f]
        self.applying_remote = True
        try:
            self.execute_move(source, ev["c"], board.towers[int(ev["t"])], board)
        finally:
            self.applying_remote = False

    def _fail(self):
        """This phone disagrees with the shared move log. The scene resyncs itself from the log (no prompt):
        at once, or after RESYNC_DELAY if the same move keeps failing."""
        if self.error:
            return
        self.error = True
        if Flow.fail_at == self.move_count:
            Flow.fails += 1
        else:
            Flow.fail_at, Flow.fails = self.move_count, 1
        self.resync_wait = 0.0 if Flow.fails <= MAX_RESYNCS else RESYNC_DELAY
        if self.drag_tile is not None:
            self._cancel_drag()

    # ---- network ----

    def _drain_session(self):
        events = list(_held_events)
        _held_events.clear()
        events += self.session.poll_events()
        for ev in events:
            kind = ev.get("type")
            if kind == "move":
                seq = int(ev["seq"])
                if seq > self.move_count:
                    self.remote_queue[seq] = ev
                elif self.applied.get(seq, ()) not in ((), (int(ev["seat"]), int(ev["f"]), ev["c"], int(ev["t"]))):
                    self._fail()  # the log holds a different move from the one I applied at this number
                # not proof of life: a timeout move can be written for a player who is gone
            elif kind == "presence":
                self.silent[int(ev["seat"])] = 0.0
                self.stale.discard(int(ev["seat"]))
            elif kind == "presence_check":
                self.stale = {int(s) for s in ev.get("stale", [])}
            elif kind == "error" and ev.get("message") == "Move rejected" and not self.finished:
                self._fail()  # the shared log holds a different move from the one I played
            elif kind == "left" and not self.finished:
                self._player_left(int(ev["seat"]), "left event")
            elif kind == "error" and ev.get("message") == "The room was closed" and not self.finished \
                    and not self.left_seats:  # after a named "left" the room closing is no news
                self._player_left(0, "room closed")  # the leaver deleted the room before "left" could be seen: seat unknown
            elif kind == "chat":
                self._show_chat(int(ev["seat"]), int(ev["i"]))

    def _player_left(self, seat, why=""):
        """A player left or dropped off: show the 'Player left' popup (it replaces an open confirm popup).
        Never once the game is decided: people leaving for Play again must not cover the results."""
        if self.finished or self.scoring_end_game or self.end_game_popup.visible:
            return
        logging.getLogger("azugo").warning(
            "player-left popup for seat %s (%s). Seconds without a presence event per seat: %s; seats the server "
            "last confirmed stale: %s; session connected: %s; leaving seats already noted: %s; move %d, round %d",
            seat, {"left event": "that player wrote left/ in the room",
                   "room closed": "the room vanished (see the 'room ... CLOSED' line just before this)",
                   }.get(why, why),
            {s: round(t) for s, t in self.silent.items()}, sorted(self.stale), self.session.connected,
            sorted(self.left_seats), self.move_count, self.round_number)
        self.left_seats.add(seat)
        name = self.player_names[seat - 1] if 1 <= seat <= len(self.player_names) else "A player"
        if self.leave_popup is not None:
            self.leave_popup.set_left_notice(name)
            show(self.leave_popup)
            game_state.mark_dirty()

    def _check_disconnects(self, dt):
        """Age every other seat's silence. It only counts while my own connection is up, and a capped step
        means resuming from the background doesn't make everyone look gone."""
        if not self.session.connected:
            return
        self.check_wait -= min(dt, 0.5)
        for seat in self.silent:
            self.silent[seat] += min(dt, 0.5)
            if self.silent[seat] > RECONNECT_SECONDS and self.check_wait <= 0:
                self.check_wait = 5.0
                self.session.check_presence()  # a live player whose event went missing is revived here
            if self.silent[seat] > DISCONNECT_SECONDS and seat in self.stale and seat not in self.left_seats:
                self._player_left(seat, f"silent {DISCONNECT_SECONDS}s")

    def _offline(self, seat):
        return self.silent.get(seat, 0.0) > OFFLINE_SECONDS

    def _name(self, seat):
        return self.player_names[seat - 1] if 1 <= seat <= len(self.player_names) else "A player"

    def _leave_popup_visible(self):
        return self.leave_popup is not None and self.leave_popup.visible

    def _status(self):
        if self.error:
            return "Syncing..."
        if self.finished:
            return ""
        if self._leave_popup_visible():
            return ""  # the popup handles the message
        if self.left_seats:
            return f"{self._name(min(self.left_seats))} left the game"
        if len(self.remote_queue) > 1:
            return "Syncing..."
        if not self.session.connected:
            return "Reconnecting..."
        if self.scoring or self.scoring_end_game or self.animating or self.new_round_popup.visible:
            return ""
        seat = self.current_player_idx
        if seat == self.my_seat:
            return "Your turn"
        if self._offline(seat):
            return f"{self._name(seat)} seems offline"
        return f"Waiting for {self._name(seat)}..."

    def _update_ui(self):
        self._set_status(self._status())

    def update(self, dt):
        if self._first_update:
            # Safety net for the redraw fix: force one full redraw on the first frame so the
            # whole game is painted even if the dirty rects from the lobby switch were partial.
            game_state.mark_dirty()
            self._first_update = False
        if not self.finished:
            self._drain_session()
            self._check_disconnects(dt)
            if self.error is None and not self._leave_popup_visible():
                self._apply_remote_moves()  # remote moves stop while the leave popup is up
            if self.error:
                self.resync_wait -= dt
                if self.resync_wait <= 0:
                    self.resync()
                    return  # this scene has been replaced
            self._update_ui()
            self._update_turn_timer(dt)
        # menu + settings + chat buttons disappear under the leave popup, as they do under the results popup
        top_visible = not (self._leave_popup_visible() or self.end_game_popup.visible)
        for button in (self.menu_button, self.settings_button, self.chat_button):
            if button.visible != top_visible:
                (show if top_visible else hide)(button)
        if not top_visible and self.chat_panel.visible:
            hide(self.chat_panel)
        super().update(dt)
        self._update_chat(dt)
        if not self.finished and self.end_game_popup.visible:
            self.finished = True  # the game is decided; nobody needs the room any more

    # ---- turn timer ----

    def _timer_running(self):
        """The clock only runs while the game is idle and waiting for a move."""
        return (not self.finished and self.error is None and not self.left_seats
                and not self.remote_queue and self.is_idle())

    def _update_turn_timer(self, dt):
        key = (self.round_number, self.move_count, self.current_player_idx)
        if key != self.turn_key:
            self.turn_key = key
            self.turn_elapsed = 0.0
        running = self._timer_running()
        if running:
            # capped steps: a lag spike or resuming from the background doesn't burn the whole turn at once
            self.turn_elapsed = min(TURN_SECONDS + HELPER_GRACE, self.turn_elapsed + min(dt, 0.5))
        self._set_bar(max(0.0, 1 - self.turn_elapsed / TURN_SECONDS)
                      if running and not self._leave_popup_visible() else None)
        if running:
            mine = self.current_player_idx == self.my_seat
            if self.turn_elapsed >= TURN_SECONDS + (0 if mine else HELPER_GRACE):
                self._expire_turn()

    def _auto_move(self):
        """(board, source, colour, tower): the timeout move for the player whose turn it is. Identical on every
        phone: canonical move order, rows preferred over the minus tower, chosen with a generator seeded from the
        room seed and the move number (never self.rng, which only tile draws may use)."""
        board = next((g for g in self.game_boards if g.idx == self.current_player_idx), None)
        if board is None:
            return None
        placements, fallback = [], []
        for source in self.factories + [self.pot]:
            tiles = list(source.tiles)
            for colour in sorted({t.colour for t in tiles if t.colour != "one"}):
                sample = next(t for t in tiles if t.colour == colour)
                fallback.append((board, source, colour, board.towers[0]))
                placements += [(board, source, colour, tower) for tower in board.towers[1:]
                               if tower.can_place(sample)]
        if not fallback and any(t.colour == "one" for t in self.pot.tiles):
            fallback.append((board, self.pot, "one", board.towers[0]))  # only the first-player token is left
        choices = placements or fallback
        if not choices:
            return None
        rng = SeededRng((seed_to_int(self.session.seed) + 0x9E3779B9 * (self.move_count + 1)) & 0xFFFFFFFF)
        return choices[rng.randrange(len(choices))]

    def _expire_turn(self):
        move = self._auto_move()
        if move is None:
            return
        board, source, colour, tower = move
        if board.idx == self.my_seat:
            if self.drag_tile is not None:  # time ran out mid-drag
                self._cancel_drag()
            self.execute_move(source, colour, tower, board)
        elif self.auto_sent_key != self.turn_key:
            # the player never moved (offline?): write the identical timeout move for them. It is not applied
            # here; it comes back through the move log like any remote move, so a real move that got there
            # first simply wins.
            self.auto_sent_key = self.turn_key
            f = len(self.factories) if source is self.pot else self.factories.index(source)
            self.session.send_move(self.move_count + 1, f, colour, tower.idx, seat=board.idx)

    def draw_overlay(self, surface):
        super().draw_overlay(surface)
        self.chat_button.draw(surface)
        for bubble in self.chat_bubbles.values():
            bubble.draw(surface)
        if self.chat_panel.visible:
            self.chat_panel.draw(surface)

    # ---- leaving ----

    def request_leave(self):
        """Menu button / back key: show the confirm popup unless the game is finished."""
        if self.finished or self.leave_popup is None:
            return
        self.leave_popup.set_confirm()
        show(self.leave_popup)
        game_state.mark_dirty()

    def stay(self):
        """Stay button on the confirm popup (also Android back while the confirm popup is open)."""
        if self.leave_popup is not None:
            hide(self.leave_popup)
            game_state.mark_dirty()

    def on_back(self):
        """Android back key / ESC: same behaviours as the menu button, plus Stay / Main menu if a popup
        is already open. No popup once the game is finished (the end popup handles that)."""
        if self.finished:
            return
        if self._leave_popup_visible():
            if self.leave_popup.mode == "confirm":
                self.stay()             # back while the confirm popup is open = Stay
            else:  # left notice
                self.leave_to_menu()    # back while the left notice is open = Main menu
        else:
            self.request_leave()

    def leave_to_menu(self):
        """Leave button on the confirm popup, Main menu on the others and on the end popup."""
        if self.leave_popup is not None:
            hide(self.leave_popup)
        self.session.leave()
        end_game_menu()

    def play_again(self):
        """Scoreboard button. Random room: search for a new random game. Private room: leave this one and meet
        the same players in a fresh room (the host starts it from the lobby)."""
        if self.leave_popup is not None:
            hide(self.leave_popup)
        Flow.fail_at, Flow.fails = -1, 0
        _held_events.clear()
        Flow.kind = "random" if self.is_random else "create"
        if self.is_random:
            self.session.quick_match(Flow.name)
        else:
            self.session.rematch(Flow.name)
        game_state.scenes.pop("online_game", None)
        switch_scene("online_lobby")

    def resync(self):
        """Rebuild the game from the full move log (the session re-sends it). The log is the truth, so a move of
        mine that lost a race against a timeout move is simply replaced by it."""
        self.session.resume()
        game_state.scenes.pop("online_game", None)
        switch_scene("online_game")


# =====================================================================
# REGISTRATION
# =====================================================================

def register_multiplayer_scenes():
    register_scene("multiplayer", MultiPlayer, "once")
    register_scene("multiplayer_mode", MultiplayerMode)
    register_scene("online_menu", OnlineMenu)
    register_scene("online_join", OnlineJoin)
    register_scene("online_lobby", OnlineLobby)
    register_scene("online_game", OnlineGame, "once")