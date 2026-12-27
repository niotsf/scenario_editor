"""Scenario Editor for Student Transfer: script reading and writing.

This is a plain Python module on purpose. Classes and containers created in
.rpy files take part in rollback, and the editor's own state must survive it.

The unit of work is a "beat": the statements between the previous line of
dialogue and the line that is on screen now. All expression changes in a beat
belong to the line on screen.
"""

import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import weakref

import renpy
import renpy.exports
from char_sprites import CharacterSprite, Person
from character import FacingLeft  # noqa: F401 (used by scenario_editor.rpy)

# When the script was loaded. Files changed after this moment no longer match
# what Ren'Py is running. Set by `start`.
loaded_at = 0

# "Do not change the expression on this line."
KEEP = "keep"

LINE_RE = re.compile(r"[^\r\n]*(?:\r\n|\n|\r)|[^\r\n]+")
ATL_SPRITE_RE = re.compile(r"""(?P<q>["'])(?P<person>\w+)\s+(?P<emotion>\w+)(?P<blush>\s+blush)?(?P=q)""")
HARD_WITH_RE = re.compile(r"\s*with\s+([hv]punch|None)\b")


# Statements that change the body of a character, with the positions of the names
# of those characters in the parsed statement.
BODY_COMMANDS = {
    "body": (0,),
    "clone": (0,),
    "swap": (1, 2),
    "morph": (2,),
    "possess": (0,),
    "deposs": (0, 3),
    "exspirit": (0,),
}

OUTFIT_COMMANDS = {
    "outfit": (0,),
}

ALL_COMMANDS = dict(BODY_COMMANDS, **OUTFIT_COMMANDS)


class EditError(Exception):
    """Something that prevents an edit, phrased for the user."""


def nothing():
    return None


class Transient:
    """Something that is never written to a save.

    The panel can be open while the game is saved or reloaded, and the variables
    of an open screen are part of the save. These lead to the script itself, which
    cannot be saved."""

    def __reduce__(self):
        return nothing, ()


# Script files ################################################################


class Script(Transient):
    """The text of one .rpy file, with the AST nodes that belong to it."""

    # filename -> mtime of our own last write.
    written = {}
    cache = {}

    def __init__(self, filename):
        self.filename = filename
        self.path = renpy.lexer.unelide_filename(filename)
        self.mtime = os.path.getmtime(self.path)

        with open(self.path, "r", encoding="utf-8", newline="") as f:
            self.data = f.read()

        self.lines = LINE_RE.findall(self.data)
        self.eol = "\r\n" if "\r\n" in self.data else "\n"

        self.nodes = {}
        for n in renpy.game.script.all_stmts:
            if n.filename == filename:
                self.nodes.setdefault(n.linenumber, []).append(n)

        # (line number, text without comments) for each logical line.
        self.logical = [(ln, text) for _fn, ln, text in renpy.lexer.list_logical_lines(self.path, self.data)]
        self.index = {ln: i for i, (ln, _text) in enumerate(self.logical)}

    @classmethod
    def get(cls, filename):
        path = renpy.lexer.unelide_filename(filename)

        if not filename.endswith(".rpy") or not os.path.isfile(path):
            raise EditError("This line cannot be edited: it is part of the game itself or of a "
                "scenario without .rpy files.")

        mtime = os.path.getmtime(path)

        if mtime > max(loaded_at, cls.written.get(filename, 0)):
            raise EditError("This file was changed outside the game. Press Shift+R to reload.")

        rv = cls.cache.get(filename)
        if rv is None or rv.mtime != mtime:
            rv = cls(filename)
            cls.cache.clear()
            cls.cache[filename] = rv
        return rv

    def statement(self, i):
        """The statement starting at logical line `i`, including its block."""
        start, text = self.logical[i]
        indent = indent_of(text)

        j = i + 1
        while j < len(self.logical) and indent_of(self.logical[j][1]) > indent:
            j += 1

        return Statement(self, start, self.logical[i:j], self.nodes.get(start, []))


def indent_of(text):
    return len(text) - len(text.lstrip(" "))


class Statement(Transient):
    def __init__(self, script, start, logical, nodes):
        self.start = start
        self.logical = logical
        last, text = logical[-1]
        # The first line after this statement.
        self.end = last + text.count("\n") + 1
        self.indent = indent_of(logical[0][1])
        self.nodes = nodes
        self.lines = script.lines[start - 1 : self.end - 1]

    def node(self, *types):
        for n in self.nodes:
            if isinstance(n, types):
                return n
        return None

    @property
    def is_with(self):
        """True for a `with` on its own line, not for `show ... with ...`."""
        return bool(self.node(renpy.ast.With)) and self.logical[0][1].lstrip().startswith("with")

    @property
    def command(self):
        """(name, arguments) of a Student Transfer statement such as `body` or `swap`."""
        n = self.node(renpy.ast.UserStatement)
        if n is None or n.line.split()[:1] == [] or n.line.split()[0] not in ALL_COMMANDS:
            return None, None
        return n.line.split()[0], n.parsed[1]

    def changes_body(self, person):
        name, args = self.command
        if name not in BODY_COMMANDS:
            return False
        if name == "morph" and args[2] is None:
            return args[0] in ("end", "finish")
        return person in [args[i] for i in BODY_COMMANDS[name]]

    @property
    def is_pause(self):
        n = self.node(renpy.ast.UserStatement)
        return bool(n) and n.line.split()[:1] == ["pause"]


def spec_of(show):
    """(image name, tag, layer, at_list, zorder, behind) of a Show node, or None for `show expression`."""
    spec = tuple(show.imspec)
    if len(spec) == 3:
        name, at_list, layer = spec
        expression = tag = zorder = None
        behind = []
    else:
        name, expression, tag, at_list, layer, zorder = spec[:6]
        behind = spec[6] if len(spec) > 6 else []

    if expression is not None:
        return None

    tag = tag or name[0]
    return name, tag, renpy.exports.default_layer(layer, tag), at_list, zorder, behind


# Beats #######################################################################


class Slot(Transient):
    """One place in the script that sets the expression of a character."""

    def __init__(self, statement, line, col, person, value, kind):
        self.statement = statement
        self.line = line
        self.col = col
        self.key = (line, col)
        self.person = person
        self.value = value
        self.kind = kind


class BackgroundSlot(Transient):
    """One scene or show statement that sets the background."""

    def __init__(self, statement, line, col, value):
        self.statement = statement
        self.line = line
        self.col = col
        self.key = (line, col)
        self.value = value


class AudioSlot(Transient):
    """One play statement that sets music or a sound."""

    def __init__(self, statement, line, col, channel, value):
        self.statement = statement
        self.line = line
        self.col = col
        self.key = (line, col)
        self.channel = channel
        self.value = value


def slots_of(statement, tag, layer):
    """The slots `statement` has for the image with `tag`."""
    show = statement.node(renpy.ast.Show)
    spec = spec_of(show) if show else None
    if spec is None or spec[1:3] != (tag, layer):
        return []

    name = spec[0]
    person = name[0]
    emotions = [i for i in name[1:] if i in renpy.store.all_emotions]
    value = (emotions[0], "blush" in name[1:]) if emotions else KEEP

    rv = [Slot(statement, statement.start, 0, person, value, "show")]

    # Expressions used inside the animation, such as "john a_1" with dissolve
    for ln, text in statement.logical[1:]:
        if "\n" in text:
            continue
        for m in ATL_SPRITE_RE.finditer(text):
            if m["person"] == person and m["emotion"] in renpy.store.all_emotions:
                rv.append(Slot(statement, ln, m.start(), person, (m["emotion"], bool(m["blush"])), "atl"))

    return rv


BLOCKERS = (
    renpy.ast.Label,
    renpy.ast.Menu,
    renpy.ast.Jump,
    renpy.ast.Call,
    renpy.ast.Return,
    renpy.ast.If,
    renpy.ast.While,
    renpy.ast.Init,
)


def message_count(statement):
    """The value of `multiple` for a say statement, 1 if it has none, 0 if it is no dialogue."""
    say = statement.node(renpy.ast.Say)
    if say is None:
        n = statement.node(renpy.ast.UserStatement)
        return 1 if n and n.line.split()[:1] in (["msg"], ["title"], ["gameover"]) else 0

    if say.arguments:
        for k, v in say.arguments.arguments:
            if k == "multiple":
                try:
                    return int(v)
                except ValueError:
                    pass
    return 1


class Beat(Transient):
    def __init__(self, filename, linenumber):
        self.script = Script.get(filename)
        script = self.script

        if linenumber not in script.index:
            raise EditError("This line could not be found in the script.")

        i = script.index[linenumber]
        self.anchor = script.statement(i)
        self.indent = self.anchor.indent
        self.statements = []

        # Dialogue shown together with (multiple=2) counts as one line.
        extra = message_count(self.anchor) - 1

        for i in range(i - 1, -1, -1):
            ln, text = script.logical[i]
            indent = indent_of(text)

            if indent > self.indent:
                # Part of a block. Its first line decides what it is.
                continue
            if indent < self.indent or ln not in script.nodes:
                break

            s = script.statement(i)

            if message_count(s):
                if extra > 0 and not self.statements and message_count(s) > 1:
                    extra -= 1
                    self.anchor = s
                    continue
                break
            if s.node(*BLOCKERS):
                break

            self.statements.insert(0, s)

            if s.node(renpy.ast.Scene):
                break

    def slots(self, tag, layer):
        rv = []
        for s in self.statements:
            if hides(s, tag, layer):
                rv = []
            rv.extend(slots_of(s, tag, layer))
        return rv

    def outfit_slot(self, person):
        """The last outfit command for `person` in this beat."""
        rv = None
        for s in self.statements:
            name, args = s.command
            if name == "outfit" and args[0] == person:
                rv = OutfitSlot(s, s.start, 0, person, args[1].strip())
        return rv

    def body_slot(self, operation, person):
        """The body command in this beat that `operation` should replace."""
        candidates = [self.anchor] + self.statements
        for s in reversed(candidates):
            name, args = s.command
            if operation.startswith("morph ") and name == "morph":
                action = operation.rpartition(" ")[2]
                if args[0] == action and args[2] == person:
                    return s
                if operation == "morph begin" and s.changes_body(person):
                    return s
            if operation.startswith("morph ") or name is None:
                continue
            if s.changes_body(person):
                return s
        return None

    def previous_slot(self, slot, tag, layer):
        """The slot that decided the expression just before `slot`, or None if the character was not there."""
        script = self.script
        statement = slot.statement
        morphed = False
        before = [i for i in slots_of(statement, tag, layer) if i.key < slot.key]
        i = script.index[statement.start]

        while True:
            for prev in reversed(before):
                if prev.value != KEEP:
                    return prev

            i -= 1
            if i < 0:
                return None

            ln = script.logical[i][0]
            if ln not in script.nodes:
                before = []
                continue

            s = script.statement(i)
            if hides(s, tag, layer):
                return None

            name, args = s.command
            if name == "morph" and layer == "master" and args[2] in (tag, None):
                # The end of a morph shows the expression given at its beginning.
                if args[0] in ("end", "finish"):
                    morphed = True
                elif args[0] == "begin" and morphed:
                    return command_slot(s, tag, args[5])

            before = [] if morphed else slots_of(s, tag, layer)

            if not before and layer == "master":
                emotion = shown_by_command(s, tag)
                if emotion:
                    return command_slot(s, tag, emotion)

    def look(self, slot, char):
        """What the character looks like at `slot`: a Person or Look, or None if unknown.

        Only what is on screen now is certain. If the body changes between the slot
        and the line on screen, the body from before that has to come from the script."""
        after = [s for s in self.statements if s.start > slot.statement.start]
        if char.layer != "master" or not any(s.changes_body(char.person_name) for s in after):
            return char.person

        outfit = None
        for i in range(self.script.index[slot.statement.start] - 1, -1, -1):
            if self.script.logical[i][0] not in self.script.nodes:
                continue
            s = self.script.statement(i)

            n = s.node(renpy.ast.UserStatement)
            if outfit is None and n and n.line.split()[:2] == ["outfit", char.person_name]:
                outfit = n.parsed[1][1].strip()

            if s.changes_body(char.person_name):
                name, args = s.command
                body = renpy.store.bodies.get(args[1]) if name == "body" else None
                if body is None or s.indent > slot.statement.indent:
                    return None
                return Look(args[1], outfit or args[2] or body.default_outfit)
        return None

    def insert_line(self):
        """Where a new `show` goes, and whether an existing `with` will animate it."""
        for s in reversed(self.statements):
            if s.command[0]:
                # Must come after this, or it would apply to the old body.
                break
            if s.is_with and not HARD_WITH_RE.match(s.logical[0][1]):
                return s.start, True
        return self.anchor.start, False

    def background_slot(self):
        """The background set by this beat, or None."""
        for s in reversed(self.statements):
            scene = s.node(renpy.ast.Scene)
            if scene and scene.imspec:
                name = spec_of(scene)[0]
                if name and name[0] in ("bg", "background", "black", "white"):
                    return BackgroundSlot(s, s.start, 0, " ".join(name))

            show = s.node(renpy.ast.Show)
            spec = spec_of(show) if show else None
            if spec and spec[1] in ("bg", "background"):
                return BackgroundSlot(s, s.start, 0, " ".join(spec[0]))
        return None

    def audio_slots(self, channel):
        """The play statements for `channel` in this beat."""
        rv = []
        for s in [self.anchor] + self.statements:
            n = s.node(renpy.ast.UserStatement)
            if n is None:
                continue
            words = n.line.split()
            if words[:2] != ["play", channel]:
                continue
            source = re.match(r"play\s+" + channel + r"\s+(.+?)\s*$", n.line)
            if source is None:
                continue
            text = s.logical[0][1]
            match = re.match(r"\s*play\s+" + channel + r"\s+", text)
            if match:
                rv.append(AudioSlot(s, s.start, match.end(), channel, source.group(1)))
        return rv

    def dialogue_slots(self):
        """The dialogue statements in this beat."""
        rv = []
        for s in self.statements + [self.anchor]:
            say = s.node(renpy.ast.Say)
            if say is not None:
                rv.append(DialogueSlot(s, s.start, 0, say.who, str(say.what), "say"))
                continue

            n = s.node(renpy.ast.UserStatement)
            if n is None or n.line.split()[:1] != ["think"]:
                continue
            quote = re.search(r'(?P<q>["\'])', n.line)
            if quote is None:
                continue
            q = quote["q"]
            start = quote.start()
            end = find_quote_end(n.line, start, q)
            if end < 0:
                continue
            raw = n.line[start : end + 1]
            try:
                text = json.loads(raw) if q == '"' else raw[1:-1]
            except (ValueError, json.JSONDecodeError):
                text = raw[1:-1]
            rv.append(DialogueSlot(s, s.start, 0, "think", text, "think"))
        return rv


class Look(Transient):
    """The part of a Person that decides which images are used."""

    def __init__(self, body, outfit):
        self.body = body
        self.outfit = outfit
        self.accessories = set()


class OutfitSlot(Transient):
    """One outfit command in the script."""

    def __init__(self, statement, line, col, person, value):
        self.statement = statement
        self.line = line
        self.col = col
        self.key = (line, col)
        self.person = person
        self.value = value


class DialogueSlot(Transient):
    """One dialogue statement in the script."""

    def __init__(self, statement, line, col, speaker, text, kind):
        self.statement = statement
        self.line = line
        self.col = col
        self.key = (line, col)
        self.speaker = speaker
        self.text = text
        self.kind = kind


def command_slot(statement, person, emotion):
    return Slot(statement, statement.start, 0, person, (emotion[0], "blush" in emotion), "command")


def shown_by_command(statement, tag):
    """The expression that `statement` itself gives to the character with `tag`."""
    name, args = statement.command
    if name == "swap":
        return {args[1]: args[5], args[2]: args[6]}.get(tag)
    if name == "possess" and args[0] == tag:
        return args[2]
    if name == "deposs":
        return {args[0] + "Ghost": args[1], args[3]: args[4]}.get(tag)
    if name == "exspirit" and args[0] + "Ghost" == tag:
        return args[1]
    return None


def hides(statement, tag, layer):
    if statement.node(renpy.ast.Scene):
        return layer == "master"

    name, args = statement.command
    if layer == "master":
        if name in ("exspirit", "deposs") and args[0] == tag:
            return True
        if name == "possess" and tag in (args[0] + "Ghost", args[1]) and tag != args[0]:
            return True

    hide = statement.node(renpy.ast.Hide)
    if hide is None:
        return False
    hidden = hide.imspec[2] if len(hide.imspec) > 3 else None
    return (hidden or hide.imspec[0][0]) == tag


# Characters on screen ########################################################


def find_sprite(d):
    """The CharacterSprite inside `d`. For a dissolve, the one being dissolved to."""
    if d is None:
        return None
    if isinstance(d, CharacterSprite):
        return d

    new = getattr(d, "new_widget", None)
    for child in [new] if new is not None else d.visit():
        rv = find_sprite(child)
        if rv is not None:
            return rv
    return None


def pending_swap(d, person):
    """True if an animation that is still running will change the expression by itself."""
    while isinstance(d, renpy.display.transform.Transform):
        atl = getattr(d, "atl", None)
        if atl is not None and not d.done and atl_mentions(atl, person):
            return True
        d = d.child
    return False


def atl_mentions(raw, person):
    if isinstance(raw, renpy.atl.RawMultipurpose):
        return any(m["person"] == person for expr, _with in raw.expressions for m in ATL_SPRITE_RE.finditer(expr))
    if isinstance(raw, renpy.atl.RawBlock):
        return any(atl_mentions(i, person) for i in raw.statements)
    if isinstance(raw, renpy.atl.RawParallel):
        return any(atl_mentions(i, person) for i in raw.blocks)
    if isinstance(raw, renpy.atl.RawChoice):
        return any(atl_mentions(i, person) for _chance, i in raw.choices)
    return False


class Character(Transient):
    """A character that is on screen during the current beat."""

    def __init__(self, beat, tag, layer, displayable, sprite):
        self.beat = beat
        self.tag = tag
        self.layer = layer
        self.key = (layer, tag)
        self.person_name = sprite.person_name
        self.person = getattr(renpy.store, self.person_name)
        self.live = (sprite.emotion, sprite.blushing)
        self.slots = beat.slots(tag, layer)
        self.swap_warning = not self.slots and pending_swap(displayable, self.person_name)

        name = str(self.person.name or self.person_name)
        self.label = name if tag == self.person_name else "{} ({})".format(name, tag)

    def slot(self, key):
        for i in self.slots:
            if i.key == key:
                return i
        return None

    def can_keep(self, key):
        slot = self.slot(key)
        if slot is None:
            return True
        prev = self.beat.previous_slot(slot, self.tag, self.layer)
        return prev is not None and self.has(prev.value, key)

    def has(self, value, key):
        """False if the character has no such expression at the slot with `key`."""
        return any(value[0] in i for i in self.poses(key).values())

    def slot_label(self, slot):
        shows = [i for i in self.slots if i.kind == "show"]
        if slot.kind == "show":
            return "Show {}".format(shows.index(slot) + 1) if len(shows) > 1 else "Start"
        atl = [i for i in self.slots if i.kind == "atl"]
        return "In animation {}".format(atl.index(slot) + 1) if len(atl) > 1 else "In animation"

    def look(self, key):
        slot = self.slot(key)
        return self.person if slot is None else self.beat.look(slot, self)

    def is_live(self, key):
        """True if the slot applies to the body that is on screen now."""
        return self.look(key) is self.person

    def poses(self, key):
        """{pose: [emotion]} that can be used at the slot with `key`."""
        look = self.look(key)
        if look is None:
            return {}

        rv = poses_of(look)
        if look is not self.person and not self.replaced(self.slot(key)):
            # Still visible after the change, so the new body needs it too.
            live = poses_of(self.person)
            rv = {k: [i for i in v if i in live.get(k, ())] for k, v in rv.items()}
            rv = {k: v for k, v in rv.items() if v}
        return rv

    def outfits(self, key, emotion):
        """Outfits that support the current expression."""
        look = self.look(key)
        if look is None:
            return []

        body = renpy.store.bodies[look.body.replace("Ghost", "")]
        pose_name = emotion.rpartition("_")[0]
        pose = body.poses.get(pose_name)
        if pose is None:
            return []

        face = emotion.rpartition("_")[2]
        return sorted(
            outfit for outfit in pose.outfits
            if pose.select_face_img(face, False, outfit, look.accessories)
        )

    def replaced(self, slot):
        """True if something after the body change gives a new expression."""
        changed = False
        for s in self.beat.statements:
            if s.start <= slot.statement.start:
                continue
            changed = changed or s.changes_body(self.person_name)
            if changed and (slots_of(s, self.tag, self.layer) or shown_by_command(s, self.tag)):
                return True
            if s.command[0] == "morph" and s.command[1][0] in ("end", "finish"):
                return True
        return False


def poses_of(look):
    body = renpy.store.bodies[look.body.replace("Ghost", "")]
    rv = {}

    for name in sorted(body.poses):
        pose = body.poses[name]
        if look.outfit not in pose.outfits:
            continue
        faces = []
        for face in sorted(pose.faces, key=renpy.store.natural_sort_key):
            if pose.select_face_img(face, False, look.outfit, look.accessories):
                faces.append("{}_{}".format(name, face))
        if faces:
            rv[name] = faces
    return rv


def current_beat():
    name = renpy.game.context().current
    node = renpy.game.script.lookup(name) if name is not None else None
    if node is None:
        raise EditError("There is no script line here.")
    return Beat(node.filename, node.linenumber)


def current_characters(beat):
    rv = []
    sls = renpy.exports.scene_lists()

    for layer in renpy.config.layers:
        for tag in renpy.exports.get_showing_tags(layer, sort=True):
            d = sls.get_displayable_by_tag(layer, tag)
            sprite = find_sprite(d)
            if sprite is None or not isinstance(getattr(renpy.store, sprite.person_name, None), Person):
                continue
            rv.append(Character(beat, tag, layer, d, sprite))
    return rv


def current_background():
    """The background currently shown on the master layer."""
    images = renpy.game.context().images
    for tag in ("bg", "background", "black", "white"):
        if images.showing("master", (tag,)):
            attrs = images.get_attributes("master", tag)
            return " ".join((tag,) + attrs)
    return None


def available_backgrounds():
    """Background image names that can be used in a scene statement."""
    rv = []
    for name in renpy.exports.list_images():
        first = name.split()[0]
        if first in ("bg", "background", "black", "white"):
            rv.append(name)
    current = current_background()
    if current and current not in rv:
        rv.append(current)
    return sorted(rv, key=renpy.store.natural_sort_key)


def available_audio(channel):
    """[(label, script expression)] from the `music` or `sfx` directories."""
    folder = "music" if channel == "music" else "sfx"
    choices = {}

    for _dirname, filename in renpy.loader.listdirfiles():
        normalized = filename.replace("\\", "/")
        parts = normalized.split("/")
        if folder not in parts:
            continue

        folder_index = parts.index(folder)
        relative = "/".join(parts[folder_index + 1 :])
        stem = relative.rpartition(".")[0]
        if stem:
            choices[stem] = repr(normalized)

    # Aliases can have a different name from the file, such as bgm_mirage.
    namespace = getattr(renpy.store, "audio", None)
    audio_aliases = set()
    if namespace is not None:
        for name, value in vars(namespace).items():
            if name.startswith("_"):
                continue

            values = value if isinstance(value, (list, tuple)) else [value]
            for path in values:
                if not isinstance(path, str):
                    continue
                parts = path.replace("\\", "/").split("/")
                if folder in parts:
                    choices[name] = name
                    audio_aliases.add(name)
                    break

    # Some base-game music aliases are declared in timestamps.yml rather than
    # in the audio namespace exposed to the editor.
    if channel == "music":
        try:
            with renpy.loader.load("music/timestamps.yml") as f:
                timestamp_data = f.read().decode("utf-8")
        except (OSError, IOError, UnicodeError):
            timestamp_data = ""

        timestamp = {}
        alias = None
        for line in timestamp_data.splitlines():
            if line and not line[0].isspace() and line.rstrip().endswith(":"):
                alias = line.rstrip()[:-1].strip()
                timestamp[alias] = {}
            elif alias and ":" in line:
                key, value = line.strip().split(":", 1)
                timestamp[alias][key.strip()] = value.strip().strip("\"'")

        files = {repr(i.replace("\\", "/")) for _d, i in renpy.loader.listdirfiles()}
        for name, data in timestamp.items():
            filename = data.get("filename")
            category = data.get("category")
            if not filename:
                continue

            if category == "single":
                path = "music/loopable-single/" + filename
                if repr(path) in files:
                    choices[name] = name if name in audio_aliases else repr(path)
            elif category == "double":
                paths = [
                    "music/loopable-double/once/" + filename,
                    "music/loopable-double/loop/" + filename,
                ]
                if all(repr(i) in files for i in paths):
                    choices[name] = name if name in audio_aliases else repr(paths)

    return sorted(choices.items(), key=lambda i: renpy.store.natural_sort_key(i[0]))


def available_movement_templates():
    """[(label, filename)] for movement templates in scenario_editor/movements."""
    rv = []
    for _dirname, filename in renpy.loader.listdirfiles():
        normalized = filename.replace("\\", "/")
        parts = normalized.split("/")
        if parts[:2] != ["scenario_editor", "movements"]:
            continue
        relative = "/".join(parts[2:])
        if not relative.lower().endswith(".rpy"):
            continue
        stem = relative.rpartition(".")[0]
        if not stem.startswith("movement_"):
            continue
        label = stem[len("movement_") :]
        rv.append((label, normalized))
    return sorted(rv, key=lambda i: renpy.store.natural_sort_key(i[0]))


def movement_template(name):
    """Reads a movement template by label."""
    filename = next(
        (filename for label, filename in available_movement_templates() if label == name),
        None,
    )
    if filename is None:
        raise EditError("The movement template '{}' could not be found.".format(name))
    try:
        with renpy.loader.load(filename) as f:
            data = f.read()
    except (OSError, IOError, UnicodeError) as e:
        raise EditError("Could not read movement template '{}': {}".format(name, e))
    if isinstance(data, bytes):
        try:
            data = data.decode("utf-8")
        except UnicodeError as e:
            raise EditError("Movement template '{}' is not UTF-8: {}".format(name, e))
    return re.sub(
        r"(?m)^label\s+movement_{}\s*:\s*\n".format(re.escape(name)),
        "",
        data,
        count=1,
    )


# Turning choices into text ###################################################


def value_text(value):
    if value == KEEP:
        return ""
    return value[0] + (" blush" if value[1] else "")


def is_plain(statement):
    """True for a `show john a_1` that does nothing but set the expression."""
    show = statement.node(renpy.ast.Show)
    _name, _tag, _layer, at_list, zorder, behind = spec_of(show)
    return show.atl is None and not at_list and zorder is None and not behind


def replace_show(text, slot, value):
    show = slot.statement.node(renpy.ast.Show)
    name = r"\s+".join(re.escape(i) for i in spec_of(show)[0])
    new = " ".join(i for i in (slot.person, value_text(value)) if i)
    text, count = re.subn(r"^(\ufeff?\s*show\s+)" + name + r"(?![\w-])", lambda m: m.group(1) + new, text)
    if not count:
        raise EditError("Could not understand line {}.".format(slot.line))
    return text


def replace_atl(text, slot, value):
    m = ATL_SPRITE_RE.match(text, slot.col)
    if not m:
        raise EditError("Could not understand line {}.".format(slot.line))
    new = "{0}{1} {2}{0}".format(m["q"], slot.person, value_text(value))
    return text[: m.start()] + new + text[m.end() :]


def replace_background(text, slot, value):
    match = re.match(r"^(\ufeff?\s*(?:scene|show)\s+)", text)
    if not match:
        raise EditError("Could not understand line {}.".format(slot.line))
    start = match.end()
    if not text.startswith(slot.value, start):
        raise EditError("Could not understand line {}.".format(slot.line))
    return text[:start] + value + text[start + len(slot.value) :]


def replace_audio(text, slot, value):
    match = re.match(r"^(\ufeff?\s*play\s+" + slot.channel + r"\s+)", text)
    if not match:
        raise EditError("Could not understand line {}.".format(slot.line))
    start = match.end()
    if not text.startswith(slot.value, start):
        raise EditError("Could not understand line {}.".format(slot.line))
    return text[:start] + value + text[start + len(slot.value) :]


def replace_outfit(text, slot, value):
    match = re.match(r"^(\ufeff?\s*outfit\s+" + re.escape(slot.person) + r"\s+)", text)
    if not match:
        raise EditError("Could not understand line {}.".format(slot.line))
    start = match.end()
    if not text.startswith(slot.value, start):
        raise EditError("Could not understand line {}.".format(slot.line))
    return text[:start] + value + text[start + len(slot.value) :]


def dialogue_line(speaker, text):
    quoted = json.dumps(text, ensure_ascii=False)
    if speaker is None:
        return quoted
    return "{} {}".format(speaker, quoted)


def native_dialogue_editor(text):
    """Opens a native multiline text editor. Returns (text, error)."""
    initial = tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="", delete=False
    )
    initial.write(text)
    initial.close()
    output = None

    try:
        if sys.platform == "darwin":
            output = tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="", delete=False
            )
            output.close()
            script = r'''
                on run argv
                    set inputPath to item 1 of argv
                    set outputPath to item 2 of argv
                    try
                        set initialText to read POSIX file inputPath as «class utf8»
                    on error
                        set initialText to ""
                    end try
                    set emptySentinel to "​"
                    if initialText is "" then
                        set initialText to emptySentinel
                    end if
                    try
                        set resultData to display dialog "Edit dialogue" default answer initialText buttons {"Cancel", "OK"} default button "OK" with title "Dialogue Editor"
                    on error number -128
                        error number -128
                    end try
                    if button returned of resultData is "OK" then
                        set resultText to text returned of resultData
                        if resultText is "" then
                            set resultText to ""
                        else if resultText is emptySentinel then
                            set resultText to ""
                        else if resultText starts with emptySentinel then
                            set resultText to text 2 thru -1 of resultText
                        end if
                        set outputFile to open for access outputPath with write permission
                        set eof of outputFile to 0
                        if resultText is not "" then
                            write resultText to outputFile as «class utf8»
                        end if
                        close access outputFile
                        return "OK"
                    end if
                    error number -128
                end run
            '''
            result = subprocess.run(
                ["osascript", "-e", script, initial.name, output.name],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            if result.returncode != 0:
                return None, None
            with open(output.name, "r", encoding="utf-8", newline="") as f:
                return f.read(), None

        if sys.platform == "win32":
            output = tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", newline="", delete=False
            )
            output.close()
            powershell = shutil.which("powershell.exe") or shutil.which("pwsh")
            if powershell is None:
                return None, "Native editor unavailable: PowerShell was not found."

            input_path = json.dumps(initial.name)
            output_path = json.dumps(output.name)
            script = r'''
                $inputPath = __INPUT__
                $outputPath = __OUTPUT__
                $text = [IO.File]::ReadAllText($inputPath)
                Add-Type -AssemblyName System.Windows.Forms
                Add-Type -AssemblyName System.Drawing
                $form = New-Object Windows.Forms.Form
                $form.Text = "Dialogue Editor"
                $form.StartPosition = "CenterScreen"
                $form.MinimumSize = [Drawing.Size]::new(500, 320)
                $form.Size = [Drawing.Size]::new(700, 500)
                $textBox = New-Object Windows.Forms.TextBox
                $textBox.Dock = "Fill"
                $textBox.Multiline = $true
                $textBox.WordWrap = $true
                $textBox.ScrollBars = "Vertical"
                $textBox.AcceptsReturn = $true
                $textBox.AcceptsTab = $true
                $textBox.Text = $text
                $panel = New-Object Windows.Forms.Panel
                $panel.Dock = "Bottom"
                $panel.Height = 45
                $ok = New-Object Windows.Forms.Button
                $ok.Text = "OK"
                $ok.DialogResult = "OK"
                $ok.Location = [Drawing.Point]::new(470, 8)
                $ok.Size = [Drawing.Size]::new(90, 28)
                $cancel = New-Object Windows.Forms.Button
                $cancel.Text = "Cancel"
                $cancel.DialogResult = "Cancel"
                $cancel.Location = [Drawing.Point]::new(370, 8)
                $cancel.Size = [Drawing.Size]::new(90, 28)
                $panel.Controls.Add($ok)
                $panel.Controls.Add($cancel)
                $form.Controls.Add($textBox)
                $form.Controls.Add($panel)
                $form.AcceptButton = $ok
                $form.CancelButton = $cancel
                $form.Add_Shown({
                    $textBox.Focus()
                    $textBox.SelectionStart = $textBox.Text.Length
                    $textBox.SelectionLength = 0
                })
                if ($form.ShowDialog() -eq [Windows.Forms.DialogResult]::OK) {
                    [IO.File]::WriteAllText($outputPath, $textBox.Text, [Text.UTF8Encoding]::new($false))
                    exit 0
                }
                exit 1
            '''
            script = script.replace("__INPUT__", input_path).replace("__OUTPUT__", output_path)
            result = subprocess.run(
                [powershell, "-NoProfile", "-STA", "-Command", script],
                capture_output=True,
                text=True,
                encoding="utf-8",
            )
            if result.returncode != 0:
                return None, None
            with open(output.name, "r", encoding="utf-8", newline="") as f:
                return f.read(), None

        if sys.platform.startswith("linux"):
            zenity = shutil.which("zenity")
            if zenity is not None:
                result = subprocess.run(
                    [
                        zenity,
                        "--text-info",
                        "--editable",
                        "--title=Dialogue Editor",
                        "--filename=" + initial.name,
                        "--width=700",
                        "--height=500",
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                )
                if result.returncode != 0:
                    return None, None
                return result.stdout, None

            kdialog = shutil.which("kdialog")
            if kdialog is not None:
                result = subprocess.run(
                    [kdialog, "--textinputbox", "Edit dialogue", text, "700x500"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                )
                if result.returncode != 0:
                    return None, None
                return result.stdout, None

            return None, "Native editor unavailable: zenity and kdialog were not found."

        return None, "Native editor unavailable on this platform."

    except (OSError, UnicodeError, subprocess.SubprocessError) as e:
        return None, "Native editor failed: {}".format(e)
    finally:
        try:
            os.unlink(initial.name)
        except OSError:
            pass
        if output is not None:
            try:
                os.unlink(output.name)
            except OSError:
                pass


def find_quote_end(text, start, q):
    """The end of a quoted string, respecting escaped quotes."""
    end = start + 1
    while end < len(text):
        if text[end] == "\\":
            end += 2
            continue
        if text[end] == q:
            return end
        end += 1
    return -1


def replace_dialogue(text, slot, speaker, value):
    """Replaces the quoted text and speaker in a simple dialogue line."""
    if len(slot.statement.logical) != 1:
        raise EditError("This dialogue spans multiple lines and cannot be edited.")

    quote = re.search(r'(?<!\\)(["\'])', text)
    if quote is None:
        raise EditError("Could not understand line {}.".format(slot.line))

    q = quote.group(1)
    triple = text.startswith(q * 3, quote.start())
    length = 3 if triple else 1
    start = quote.start()
    end = text.find(q * length, start + length) if triple else find_quote_end(text, start, q)
    if end < 0:
        raise EditError("Could not understand line {}.".format(slot.line))

    indent = re.match(r"^\ufeff?\s*", text).group(0)
    prefix = text[:start]
    if speaker is None:
        prefix = indent
    elif slot.speaker is None:
        prefix = indent + speaker + " "
    elif speaker != slot.speaker:
        tail = prefix[len(indent):]
        tail = re.sub(r"^" + re.escape(slot.speaker) + r"\b", "", tail)
        prefix = indent + speaker + " " + tail.lstrip()
    else:
        prefix = text[:start]

    return prefix + json.dumps(value, ensure_ascii=False) + text[end + length :]


def replace_body_command(text, commands):
    """Replaces one body-command line by one or more command lines."""
    match = re.match(r"^(\ufeff?\s*)", text)
    indent = match.group(1)
    content = text.rstrip("\r\n")
    eol = text[len(content) :]
    return [indent + command + eol for command in commands]


def replace_movement_template(template, person, position, facing):
    """Turns a movement template into indented script lines for `person`."""
    template = dedent(template.splitlines(True))
    header = re.compile(r"(?m)^([ \t]*show[ \t]+)target([ \t]*):")
    attrs = " at " + position
    if facing:
        attrs += ", " + facing
    template, count = header.subn(
        lambda m: m.group(1) + person + attrs + m.group(2) + ":",
        template,
        count=1,
    )
    if count != 1:
        raise EditError("A movement template must contain `show john:`.")
    return template.splitlines()


def build_edits(beat, characters, staged, transition="exchange",
                background_choice=None, audio_staged=None, outfit_staged=None,
                body_staged=None, movement_staged=None, dialogue_staged=None):
    """Turns {character key: {slot key or None: value}} into [(start, end, new lines)].

    `None` as slot key stands for a new `show` statement."""

    edits = {}  # start -> (statement, lines)
    removed = set()
    added = []
    body_added = []
    movement_added = []
    dialogue_added = []
    generic_added = False
    outfit_added = []
    scene_added = []

    def chosen(char, slot):
        value = staged.get(char.key, {}).get(slot.key, slot.value)
        if value != KEEP:
            return value
        prev = beat.previous_slot(slot, char.tag, char.layer)
        return chosen(char, prev) if prev else None

    body_order = {
        "body": 0,
        "morph begin": 1,
        "morph do": 2,
        "morph end": 3,
        "possess": 4,
        "swap": 5,
        "clone": 6,
        "exspirit": 7,
    }
    body_items = sorted(
        (body_staged or {}).items(),
        key=lambda i: (body_order.get(i[0][0], 99), repr(i[0]))
    )
    for key, (command, _preview) in body_items:
        operation = key[0]
        char = next((i for i in characters if i.key in key), None)
        if char is None:
            continue
        commands = command if isinstance(command, (list, tuple)) else [command]
        slot = beat.body_slot(operation, char.person_name)
        if slot:
            s = slot.statement
            _s, lines = edits.setdefault(s.start, (s, list(s.lines)))
            i = slot.line - s.start
            lines[i : i + 1] = replace_body_command(lines[i], commands)
        else:
            body_added.extend(commands)

    def body_preview(char):
        for _key, (_command, preview) in (body_staged or {}).items():
            if char.key in preview:
                return preview[char.key]
        return None

    def expression_for(char):
        values = staged.get(char.key, {})
        if values:
            value = values[list(values)[-1]]
            if value != KEEP:
                return value
        preview = body_preview(char)
        if preview:
            return preview[2]
        return char.live

    for char in characters:
        movement = (movement_staged or {}).get(char.key)
        if movement is None:
            continue
        position, facing, move_transition, template_name = movement
        emotion = expression_for(char)
        if template_name:
            template = movement_template(template_name)
            movement_added.extend(
                replace_movement_template(template, char.person_name, position, facing)
            )
            if move_transition:
                movement_added.append("with " + move_transition)
        else:
            line = "show {} {}".format(char.person_name, value_text(emotion))
            if char.tag != char.person_name:
                line += " as " + char.tag
            if char.layer != renpy.exports.default_layer(None, char.tag):
                line += " onlayer " + char.layer
            line += " at " + position
            if facing:
                line += ", " + facing
            if move_transition:
                line += " with " + move_transition
            movement_added.append(line)

    for key, change in sorted(
        (dialogue_staged or {}).items(),
        key=lambda i: (i[0] is not None, repr(i[0]))
    ):
        operation, speaker, value = change
        if key is None:
            if operation == "edit":
                dialogue_added.append(dialogue_line(speaker, value))
            continue

        slot = next((i for i in beat.dialogue_slots() if i.key == key), None)
        if slot is None:
            continue
        if operation == "delete":
            removed.add(slot.statement.start)
            continue
        s = slot.statement
        _s, lines = edits.setdefault(s.start, (s, list(s.lines)))
        i = slot.line - s.start
        lines[i] = replace_dialogue(lines[i], slot, speaker, value)

    for char in characters:
        for key, value in sorted(staged.get(char.key, {}).items(), key=lambda i: i[0] or (0, 0), reverse=True):
            if key is None:
                if value != KEEP:
                    line = "show {} {}".format(char.person_name, value_text(value))
                    if char.tag != char.person_name:
                        line += " as " + char.tag
                    if char.layer != renpy.exports.default_layer(None, char.tag):
                        line += " onlayer " + char.layer
                    added.append(line)
                continue

            slot = char.slot(key)
            if slot is None or slot.value == value:
                continue
            s = slot.statement

            if value == KEEP:
                prev = beat.previous_slot(slot, char.tag, char.layer)
                if prev is None:
                    raise EditError("{} has no earlier expression to keep.".format(char.label))
                if slot.kind == "show" and is_plain(s):
                    removed.add(s.start)
                    continue
                # `show john:` keeps the attributes of the last show statement,
                # which is not what is visible if an animation changed it since.
                if slot.kind == "atl" or prev.kind == "atl":
                    value = chosen(char, prev)

            _s, lines = edits.setdefault(s.start, (s, list(s.lines)))
            i = slot.line - s.start
            lines[i] = (replace_show if slot.kind == "show" else replace_atl)(lines[i], slot, value)

    for char in characters:
        value = (outfit_staged or {}).get(char.key)
        if value is None:
            continue
        slot = beat.outfit_slot(char.person_name)
        if slot:
            s = slot.statement
            _s, lines = edits.setdefault(s.start, (s, list(s.lines)))
            i = slot.line - s.start
            lines[i] = replace_outfit(lines[i], slot, value)
        else:
            outfit_added.append("outfit {} {}".format(char.person_name, value))

    if background_choice is not None:
        slot = beat.background_slot()
        if slot:
            s = slot.statement
            _s, lines = edits.setdefault(s.start, (s, list(s.lines)))
            i = slot.line - s.start
            lines[i] = replace_background(lines[i], slot, background_choice)
        else:
            scene_added.append("scene " + background_choice)
            generic_added = True

    for (channel, key), value in sorted(
        (audio_staged or {}).items(),
        key=lambda i: (i[0][0], i[0][1] is not None, repr(i[0][1]))
    ):
        slot = next((i for i in beat.audio_slots(channel) if i.key == key), None)
        if key is not None and slot is None:
            continue
        if key is None:
            added.append("play {} {}".format(channel, value))
            continue
        if slot.value == value:
            continue
        s = slot.statement
        _s, lines = edits.setdefault(s.start, (s, list(s.lines)))
        i = slot.line - s.start
        lines[i] = replace_audio(lines[i], slot, value)

    rv = [(s.start, s.end, lines) for s, lines in edits.values()]
    by_start = {s.start: s for s in beat.statements}
    rv += [(ln, by_start[ln].end, []) for ln in removed]

    eol = beat.script.eol
    indent = " " * beat.indent
    insert_at, has_with = beat.insert_line()

    generic_added = generic_added or bool(body_added or outfit_added or added)
    added = scene_added + body_added + outfit_added + movement_added + dialogue_added + added
    if added:
        lines = [indent + i + eol for i in added]
        if not has_with and generic_added:
            lines.append(indent + "with " + transition + eol)
            if insert_at > 1 and beat.script.lines[insert_at - 2].strip():
                lines.insert(0, eol)
        rv.append((insert_at, insert_at, lines))

    # A `with` that has nothing left to animate would only cost time.
    previous = []
    for s in beat.statements:
        if s.is_with:
            if previous and all(i.start in removed for i in previous) and not (added and insert_at == s.start):
                rv.append((s.start, s.end, []))
            previous = []
        elif s.is_pause:
            previous = []
        else:
            previous.append(s)

    return sorted(rv, key=lambda i: (i[0], i[1]))


def diff_edits(script, edits):
    """The changed lines as [("-" or "+", line number, text)]. Removed lines have
    their current line number, added lines the one they will get."""
    rv = []
    shift = 0
    for start, end, lines in edits:
        old = script.lines[start - 1 : end - 1]
        for op, a, b, c, d in difflib.SequenceMatcher(None, old, lines, autojunk=False).get_opcodes():
            if op != "equal":
                rv += [("-", start + i, old[i].rstrip()) for i in range(a, b)]
                rv += [("+", start + shift + i, lines[i].rstrip()) for i in range(c, d)]
        shift += len(lines) - (end - start)
    return rv


def script_rows(beat, edits, context):
    """The script up to and including the current line, with `edits` marked in it.

    Returns [(sign, line number, text, part)]. The part is "before" for the
    `context` lines leading up to the beat, "beat", or "line" for the current line."""
    script = beat.script
    beat_start = min([s.start for s in beat.statements] + [beat.anchor.start])
    first = max(1, beat_start - context)
    rows = []

    def add(sign, number, text, line):
        part = "before" if line < beat_start else "beat" if line < beat.anchor.start else "line"
        rows.append((sign, number, text.lstrip("\ufeff").rstrip(), part))

    def unchanged(start, end, shift):
        for i in range(start, end):
            add(" ", i + shift, script.lines[i - 1], i)

    line = first
    shift = 0
    for start, end, lines in edits:
        unchanged(line, start, shift)
        old = script.lines[start - 1 : end - 1]
        for op, a, b, c, d in difflib.SequenceMatcher(None, old, lines, autojunk=False).get_opcodes():
            if op == "equal":
                unchanged(start + a, start + b, shift + c - a)
                continue
            for i in range(a, b):
                add("-", start + i, old[i], start + i)
            for i in range(c, d):
                # Belongs to the beat, also when it is added just before the current line.
                add("+", start + shift + i, lines[i], beat_start if start <= beat.anchor.start else start)
        line = end
        shift += len(lines) - (end - start)
    unchanged(line, beat.anchor.end, shift)

    depth = min([indent_of(i[2]) for i in rows if i[2]] or [0])
    return [(sign, number, text[depth:], part) for sign, number, text, part in rows]


# Applying edits ##############################################################


def apply_edits(filename, edits):
    """Writes `edits` to disk and into the running script. Returns the edits that undo them."""
    script = Script.get(filename)

    if not edits:
        return []

    # The parser changes this, and it shows up in unrelated error reports.
    exception_info = renpy.game.exception_info

    # Check that everything parses before anything is touched.
    for start, _end, lines in edits:
        if lines:
            parse_check(filename, lines, start)

    inverse = []
    shift = 0
    for start, end, lines in edits:
        inverse.append((start + shift, start + shift + len(lines), script.lines[start - 1 : end - 1]))
        shift += len(lines) - (end - start)

    new_lines = list(script.lines)
    for start, end, lines in reversed(edits):
        new_lines[start - 1 : end - 1] = lines

    backup(script)
    write_file(script, "".join(new_lines))

    # From the bottom up, so the line numbers of the remaining edits stay valid.
    for start, end, lines in reversed(edits):
        swap_nodes(filename, start, end, lines)

    renpy.game.script.analyze()
    renpy.game.exception_info = exception_info
    Script.cache.clear()
    return inverse


def dedent(lines):
    depth = min(indent_of(i) for i in lines if i.strip() and not i.lstrip().startswith("#"))
    rv = []
    for i in lines:
        i = i.rstrip("\r\n")
        rv.append((i.lstrip(" ") if i[:depth].strip() else i[depth:]) + "\n")
    return "".join(rv)


def parse_check(filename, lines, linenumber):
    del renpy.parser.parse_errors[:]
    try:
        ok = renpy.parser.parse(filename, dedent(lines), linenumber=linenumber) is not None
    finally:
        errors = list(renpy.parser.parse_errors)
        del renpy.parser.parse_errors[:]
        renpy.parser.deferred_parse_errors.clear()
    if not ok:
        raise EditError("The new script does not parse, nothing was changed.\n" + "\n".join(map(str, errors)))


backed_up = set()


def backup(script):
    """Keeps the version of the file from before the first edit of this session."""
    if script.path in backed_up:
        return
    folder = os.path.join(renpy.config.savedir or renpy.config.basedir, "scenario_editor_backups")
    os.makedirs(folder, exist_ok=True)
    name = "{}-{}.txt".format(script.filename.replace("/", "_"), time.strftime("%Y%m%d-%H%M%S"))
    with open(os.path.join(folder, name), "w", encoding="utf-8", newline="") as f:
        f.write(script.data)
    backed_up.add(script.path)


def write_file(script, data):
    temp = script.path + ".tmp"
    with renpy.loader.auto_lock:
        with open(temp, "w", encoding="utf-8", newline="") as f:
            f.write(data)
        os.replace(temp, script.path)
        # Prevents an automatic reload; the running script is updated as well.
        renpy.loader.add_auto(script.path, force=True)

    Script.written[script.filename] = os.path.getmtime(script.path)

    # Ren'Py's own line cache, used by the interactive director, is now stale.
    renpy.scriptedit.files.discard(script.filename)
    for k in [k for k in renpy.scriptedit.lines if k[0] == script.filename]:
        del renpy.scriptedit.lines[k]


def swap_nodes(filename, start, end, lines):
    """Replaces the AST nodes of lines [start, end) by those for `lines`."""
    script = renpy.game.script
    mine = [n for n in script.all_stmts if n.filename == filename]
    old = [n for n in mine if start <= n.linenumber < end]

    if old:
        nexts = {id(n.next) for n in old}
        ids = {id(n) for n in old}
        first = next(n for n in old if id(n) not in nexts)
        after = next(n for n in old if id(n.next) not in ids).next
    else:
        line = min(n.linenumber for n in mine if n.linenumber >= end)
        first = after = statement_head(mine, line)

    delta = len(lines) - (end - start)
    for n in mine:
        if n.linenumber >= end:
            n.linenumber += delta

    block = []
    if any(i.strip() for i in lines):
        count = len(script.all_stmts)
        block, _init = script.load_string(filename, dedent(lines), linenumber=start)
        ret = block.pop()
        new = [n for n in script.all_stmts[count:] if n is not ret]
        del script.all_stmts[count:]
        renpy.ast.chain_block(block, after)
    else:
        new = []

    entry = block[0] if block else after

    for n in script.all_stmts:
        n.replace_next(first, entry)

    for n in old or [after]:
        for context in renpy.game.contexts:
            context.replace_node(n, entry)
        renpy.game.log.replace_node(n, entry)

    # Anything that still refers to a removed statement, such as a save.
    for n in old:
        script.namemap[n.name] = entry

    ids = {id(n) for n in old}
    script.all_stmts = [n for n in script.all_stmts if id(n) not in ids] + new


def statement_head(nodes, line):
    """The node that is executed first for the statement on `line`.

    The caption of a menu runs before the menu itself, and a say statement can
    be wrapped in a translate node."""
    here = [n for n in nodes if n.linenumber == line]
    nexts = {id(n.next) for n in here}
    head = next((n for n in here if id(n) not in nexts), here[0])

    while True:
        for n in nodes:
            if n.next is head and n.linenumber >= line and isinstance(n, (renpy.ast.Say, renpy.ast.Translate)):
                head = n
                break
        else:
            return head


# Live preview ################################################################

# person name -> (emotion, blush, outfit, body). Only changes what is drawn: the
# transforms around the sprite, and so all animations, are left running.
preview = {}

# The sprites that have been drawn, by id. The game has a sprite for every
# expression of everyone (tens of thousands), far too many to refresh them all.
drawn = weakref.WeakValueDictionary()


def install_preview():
    if hasattr(CharacterSprite, "_scenario_editor_original"):
        return

    original = CharacterSprite._get_objects_and_images

    def _get_objects_and_images(self, fatal):
        drawn[id(self)] = self
        value = preview.get(self.person_name)
        if value is None:
            return original(self, fatal)

        person = getattr(renpy.store, self.person_name)
        saved = self.emotion, self.blushing, person.outfit, person.body
        self.emotion, self.blushing, person.outfit, person.body = value
        try:
            return original(self, fatal)
        finally:
            self.emotion, self.blushing, person.outfit, person.body = saved

    CharacterSprite._scenario_editor_original = original
    CharacterSprite._get_objects_and_images = _get_objects_and_images


def set_preview(values):
    changed = {k for k in set(values) | set(preview) if values.get(k) != preview.get(k)}
    if not changed:
        return

    preview.clear()
    preview.update(values)
    for sprite in list(drawn.values()):
        if sprite.person_name in changed:
            sprite.make_dirty()
            renpy.display.render.redraw(sprite, 0)


# Thumbnails ##################################################################


class Thumbnail(renpy.display.core.Displayable):
    """An expression in the grid.

    Loading one takes several milliseconds, so only a few are loaded in each frame
    and the others stay empty until it is their turn."""

    # Seconds of loading per frame.
    BUDGET = 0.012

    # What each thumbnail shows -> the thumbnail.
    cache = {}
    # (body, pose) -> the part of the sprite with the face.
    crops = {}

    frame = None
    spent = 0

    def __init__(self, size, make_image):
        super().__init__()
        self.size = size
        self.make_image = make_image
        self.image = None

    def render(self, width, height, st, at):
        rv = renpy.display.render.Render(self.size, self.size)

        if self.image is None:
            frame = renpy.display.interface.frame_time
            if frame != Thumbnail.frame:
                Thumbnail.frame = frame
                Thumbnail.spent = 0
            if Thumbnail.spent >= self.BUDGET:
                renpy.display.render.redraw(self, 0)
                return rv

            start = time.perf_counter()
            self.image = self.make_image()
            image = renpy.display.render.render(self.image, width, height, st, at)
            Thumbnail.spent += time.perf_counter() - start
        else:
            image = renpy.display.render.render(self.image, width, height, st, at)

        rv.blit(image, (0, 0))
        return rv


# Editor state ################################################################


class Editor(Transient):
    def __init__(self):
        self.active = False
        self.side = 1.0
        self.docked = True
        self.zoomed = False
        self.script_scroll = renpy.display.behavior.Adjustment(range=0, value=0)
        self.reset()
        self.undo_stack = []
        self.message = ""
        self.transition = "exchange"

    def reset(self):
        self.place = None
        self.beat = None
        self.characters = []
        self.staged = {}
        self.outfit_staged = {}
        self.body_staged = {}
        self.movement_staged = {}
        self.dialogue_staged = {}
        self.mode = "expressions"
        self.background_choice = None
        self.audio_staged = {}
        self.audio_slot_key = None
        self.hover = None
        self.hover_outfit = None
        self.char_key = None
        self.slot_key = None
        self.pose = None
        self.blush = False
        self.body_operation = "body"
        self.body_name = None
        self.body_outfit = None
        self.body_target = None
        self.body_emotion = None
        self.movement_position = "center"
        self.movement_facing = None
        self.movement_transition = "move"
        self.movement_template = None
        self.dialogue_slot_key = None
        self.dialogue_speaker = None
        self.dialogue_text = ""
        self.error = ""
        self.view = None

    def reset_for_line(self):
        mode = self.mode
        self.reset()
        self.mode = mode

    # Reading

    def toggle(self):
        self.active = not self.active
        self.reset_for_line()
        self.message = ""
        set_preview({})

    def sync(self):
        """Called at the start of each interaction; rereads the script when the line changes."""
        if not self.active or renpy.game.context().current is None:
            return

        if renpy.config.skipping:
            # Nothing can be edited now. Read the line where skipping stops.
            self.place = None
            self.hover = None
            set_preview({})
            return

        node = renpy.game.script.lookup(renpy.game.context().current)
        if isinstance(node, renpy.ast.With):
            # A transition on the way to the next line.
            return

        place = node.name, len(renpy.game.log.log), len(self.undo_stack)
        if place == self.place:
            return

        char_key, side_message = self.char_key, self.message
        self.reset_for_line()
        self.place = place
        self.message = side_message
        set_preview({})

        try:
            self.beat = current_beat()
            self.characters = current_characters(self.beat)
        except EditError as e:
            self.error = str(e)
            return

        if self.characters:
            keys = [i.key for i in self.characters]
            self.select(char_key if char_key in keys else self.speaker_key() or keys[0])

    def speaker_key(self):
        speaker = getattr(renpy.store, "_speaker", None)
        for i in self.characters:
            if i.person is speaker:
                return i.key
        return None

    @property
    def char(self):
        for i in self.characters:
            if i.key == self.char_key:
                return i
        return None

    def value(self, char=None, slot_key=0):
        """The chosen or existing value of a slot. KEEP if there is no show statement."""
        char = char or self.char
        key = self.slot_key if slot_key == 0 else slot_key
        staged = self.staged.get(char.key, {})
        if key in staged:
            return staged[key]
        slot = char.slot(key)
        return slot.value if slot else KEEP

    def shown_value(self):
        """The expression to highlight: the one of the slot, or else what is on screen."""
        value = self.value()
        if value != KEEP:
            return value
        slot = self.char.slot(self.slot_key)
        if slot is None:
            return self.char.live
        prev = self.beat.previous_slot(slot, self.char.tag, self.char.layer)
        return prev.value if prev else self.char.live

    def has_staged(self):
        return bool(
            self.staged or self.outfit_staged or self.body_staged or self.movement_staged
            or self.dialogue_staged
            or self.background_choice is not None or self.audio_staged
        )

    def background_original(self):
        if self.beat is None:
            return current_background()
        slot = self.beat.background_slot()
        return slot.value if slot else current_background()

    def background_value(self):
        return self.background_choice or self.background_original()

    def backgrounds(self):
        rv = available_backgrounds()
        current = self.background_original()
        if current and current not in rv:
            rv.append(current)
        return rv

    def audio_slots(self, channel):
        return self.beat.audio_slots(channel)

    def audio_original(self):
        slot = next((i for i in self.audio_slots(self.mode) if i.key == self.audio_slot_key), None)
        return slot.value if slot else KEEP

    def audio_value(self):
        key = self.mode, self.audio_slot_key
        return self.audio_staged.get(key, self.audio_original())

    def audio_choices(self):
        rv = available_audio(self.mode)
        current = self.audio_original()
        if current != KEEP and current not in [i[1] for i in rv]:
            rv.append((current, current))
        return rv

    def audio_rows(self, columns):
        choices = self.audio_choices()
        return [
            choices[i : i + columns]
            for i in range(0, len(choices), columns)
        ]

    def outfit_original(self, char=None):
        char = char or self.char
        return char.person.outfit

    def outfit_value(self, char=None):
        char = char or self.char
        return self.outfit_staged.get(char.key, self.outfit_original(char))

    def outfits(self, char=None):
        char = char or self.char
        return char.outfits(self.slot_key, self.shown_value()[0])

    def look(self, char=None):
        char = char or self.char
        base = char.look(self.slot_key)
        if base is None:
            return None
        rv = Look(base.body, self.outfit_value(char))
        rv.accessories = set(base.accessories)
        return rv

    def body_bodies(self):
        return sorted(renpy.store.bodies, key=renpy.store.natural_sort_key)

    def body_outfits(self):
        body = renpy.store.bodies.get(self.body_name)
        if body is None:
            return []
        return sorted(body.all_outfits, key=renpy.store.natural_sort_key)

    def body_emotions(self):
        if not self.body_name or not self.body_outfit:
            return []
        look = Look(self.body_name, self.body_outfit)
        rv = []
        for emotions in poses_of(look).values():
            rv.extend(emotions)
        return sorted(set(rv), key=renpy.store.natural_sort_key)

    def body_targets(self):
        current = self.char.person_name if self.char else None
        return sorted(
            (i for i in renpy.store.characters if i != current and not i.endswith("Ghost")),
            key=renpy.store.natural_sort_key,
        )

    def body_choices(self):
        if self.body_operation in ("body", "morph begin"):
            return self.body_bodies()
        if self.body_operation in ("exspirit", "morph do", "morph end"):
            return []
        return self.body_targets()

    def body_selected(self, value):
        if self.body_operation in ("body", "morph begin"):
            return value == self.body_name
        return value == self.body_target

    def body_staged_for(self, char):
        return any(char.key in key for key in self.body_staged)

    def movement_choices(self):
        return ["left", "centerleft", "center", "centerright", "right"]

    def movement_template_names(self):
        return [label for label, _filename in available_movement_templates()]

    def movement_staged_for(self, char):
        return char.key in self.movement_staged

    def movement_value(self):
        return self.movement_staged.get(
            self.char.key,
            (
                self.movement_position,
                self.movement_facing,
                self.movement_transition,
                self.movement_template,
            ),
        )

    def dialogue_slots(self):
        return self.beat.dialogue_slots()

    def dialogue_slot(self, key):
        return next((i for i in self.dialogue_slots() if i.key == key), None)

    def dialogue_speaker_label(self, speaker):
        if speaker == "think":
            return "Think"
        if speaker is None:
            return "Narrator"
        person = getattr(renpy.store, speaker, None)
        return str(getattr(person, "name", None) or speaker)

    def dialogue_staged_for(self, key):
        return key in self.dialogue_staged

    def dialogue_speaker_choices(self):
        rv = [None, "think"] + [
            i.person_name for i in self.characters
        ]
        if self.dialogue_speaker not in rv:
            rv.append(self.dialogue_speaker)
        return rv

    def body_preview_for(self, char):
        begin = next(
            (
                preview[char.key]
                for key, (_command, preview) in self.body_staged.items()
                if key[0] == "morph begin" and char.key in preview
            ),
            None,
        )
        if begin:
            return begin
        for _key, (_command, preview) in self.body_staged.items():
            if char.key in preview:
                return preview[char.key]
        return None

    # Choosing

    def select_mode(self, mode):
        self.mode = mode
        self.hover = None
        self.hover_outfit = None
        if mode in ("sound", "music"):
            slots = self.audio_slots(mode)
            self.audio_slot_key = slots[0].key if slots else None

    def choose_background(self, value):
        self.background_choice = None if value is None or value == self.background_original() else value
        self.message = ""

    def select_audio_slot(self, key):
        self.audio_slot_key = key

    def choose_audio(self, value):
        key = self.mode, self.audio_slot_key
        if value is None or value == self.audio_original():
            self.audio_staged.pop(key, None)
        else:
            self.audio_staged[key] = value
        self.message = ""

    def choose_body_operation(self, value):
        self.body_operation = value
        if value in ("possess", "clone", "swap", "exspirit"):
            targets = self.body_targets()
            self.body_target = targets[0] if targets else None
        self.message = ""

    def choose_body_name(self, value):
        self.body_name = value
        body = renpy.store.bodies[value]
        self.body_outfit = body.default_outfit
        emotions = self.body_emotions()
        if emotions:
            self.body_emotion = (emotions[0], False)

    def choose_body_outfit(self, value):
        self.body_outfit = value
        emotions = self.body_emotions()
        if emotions:
            emotion = self.body_emotion[0] if self.body_emotion else None
            if emotion not in emotions:
                self.body_emotion = (emotions[0], False)

    def choose_body_target(self, value):
        self.body_target = value

    def choose_movement_position(self, value):
        self.movement_position = value

    def choose_movement_facing(self, value):
        self.movement_facing = value

    def choose_movement_transition(self, value):
        self.movement_transition = value

    def choose_movement_template(self, value):
        self.movement_template = value

    def select_dialogue(self, key):
        self.dialogue_slot_key = key
        change = self.dialogue_staged.get(key)
        if change and change[0] == "edit":
            self.dialogue_speaker = change[1]
            self.dialogue_text = change[2]
            return
        slot = self.dialogue_slot(key)
        if slot:
            self.dialogue_speaker = slot.speaker
            self.dialogue_text = slot.text
        else:
            self.dialogue_speaker = self.char.person_name if self.char else None
            self.dialogue_text = ""

    def choose_dialogue_speaker(self, value):
        self.dialogue_speaker = value

    def open_native_dialogue_editor(self):
        text, error = native_dialogue_editor(self.dialogue_text)
        if text is not None:
            self.dialogue_text = text
            self.message = "Text updated."
        elif error:
            self.message = error
        else:
            self.message = "Native editor canceled."

    def stage_dialogue(self):
        key = self.dialogue_slot_key
        if not self.dialogue_text.strip():
            self.message = "Dialogue text cannot be empty."
            return
        self.dialogue_staged[key] = ("edit", self.dialogue_speaker, self.dialogue_text)
        self.message = ""

    def delete_dialogue(self):
        if self.dialogue_slot_key is None:
            self.dialogue_staged.pop(None, None)
        else:
            self.dialogue_staged[self.dialogue_slot_key] = ("delete", None, None)
        self.message = ""

    def clear_dialogue(self):
        self.dialogue_staged.pop(self.dialogue_slot_key, None)
        self.message = ""

    def choose_body_emotion(self, value):
        self.body_emotion = (value, False)

    def target_emotion(self):
        target_char = next(
            (i for i in self.characters if i.person_name == self.body_target),
            None,
        )
        target_key = target_char.key if target_char else self.body_target
        if target_char:
            return target_char.live
        target = getattr(renpy.store, self.body_target)
        body = renpy.store.bodies[target.body.replace("Ghost", "")]
        for pose_name in sorted(body.poses):
            pose = body.poses[pose_name]
            if target.outfit not in pose.outfits:
                continue
            for face in sorted(pose.faces, key=renpy.store.natural_sort_key):
                if pose.select_face_img(face, False, target.outfit, target.accessories):
                    return "{}_{}".format(pose_name, face), False
        return "b_1", False

    def clear_body(self):
        if self.char:
            keys = [key for key in self.body_staged if self.char.key in key]
            for key in keys:
                del self.body_staged[key]
        self.message = ""
        self.update_preview()

    def clear_movement(self):
        if self.char:
            self.movement_staged.pop(self.char.key, None)
        self.message = ""

    def stage_movement(self):
        self.movement_staged[self.char.key] = (
            self.movement_position,
            self.movement_facing,
            self.movement_transition,
            self.movement_template,
        )
        self.message = ""

    def stage_body(self):
        char = self.char
        operation = self.body_operation
        emotion = value_text(self.body_emotion)
        preview = {}

        keys = [key for key in self.body_staged if char.key in key]
        if operation.startswith("morph "):
            if operation == "morph begin":
                keys = [key for key in keys if key[0] not in ("morph do", "morph end")]
            else:
                keys = [key for key in keys if key[0] == operation]
        for key in keys:
            del self.body_staged[key]

        if operation in ("body", "morph begin"):
            if operation == "body":
                command = "body {} {} {}".format(
                    char.person_name, self.body_name, self.body_outfit
                )
            else:
                command = "morph begin magic {} {} {} {}".format(
                    char.person_name, self.body_name, self.body_outfit, emotion
                )
            preview[char.key] = (self.body_name, self.body_outfit, self.body_emotion)
            key = ("morph begin" if operation == "morph begin" else "body", char.key)
        elif operation == "morph do":
            command = "morph do {}".format(char.person_name)
            preview[char.key] = (
                char.person.body, char.person.outfit, self.body_emotion
            )
            key = ("morph do", char.key)
        elif operation == "morph end":
            command = "morph end {}".format(char.person_name)
            preview[char.key] = (
                char.person.body, char.person.outfit, self.body_emotion
            )
            key = ("morph end", char.key)
        elif operation == "possess":
            target = getattr(renpy.store, self.body_target)
            command = [
                "exspirit {} {}".format(char.person_name, emotion),
                "possess {} {} {}".format(
                    char.person_name, self.body_target, emotion
                ),
            ]
            preview[char.key] = (target.body, target.outfit, self.body_emotion)
            key = ("possess", char.key)
        elif operation == "clone":
            target = getattr(renpy.store, self.body_target)
            command = "clone {} {}".format(char.person_name, self.body_target)
            preview[char.key] = (target.body, target.outfit, self.body_emotion)
            key = ("clone", char.key)
        elif operation == "swap":
            target = getattr(renpy.store, self.body_target)
            current = value_text(self.body_emotion)
            target_emotion = value_text(self.target_emotion())
            command = "swap {} {}:{}, {} {}:{}".format(
                char.person_name, current, current,
                self.body_target, target_emotion, target_emotion,
            )
            preview[char.key] = (target.body, target.outfit, self.target_emotion())
            target_char = next(
                (i for i in self.characters if i.person_name == self.body_target),
                None,
            )
            target_key = target_char.key if target_char else self.body_target
            if target_char:
                keys = [key for key in self.body_staged if target_char.key in key]
                for key in keys:
                    del self.body_staged[key]
                preview[target_char.key] = (
                    char.person.body, char.person.outfit, self.body_emotion
                )
            key = ("swap", char.key, target_key)
        else:
            command = "exspirit {} {}".format(char.person_name, emotion)
            preview[char.key] = (char.person.body, char.person.outfit, self.body_emotion)
            key = ("exspirit", char.key)

        self.body_staged[key] = command, preview
        self.message = ""
        self.update_preview()

    def choose_outfit(self, value):
        char = self.char
        if value == self.outfit_original(char):
            self.outfit_staged.pop(char.key, None)
        else:
            self.outfit_staged[char.key] = value
        self.message = ""
        self.hover_outfit = None
        self.update_preview()

    def select(self, key):
        self.char_key = key
        self.body_name = self.char.person.body
        self.body_outfit = self.char.person.outfit
        self.body_target = next(iter(self.body_targets()), None)
        self.body_emotion = self.shown_value()
        movement = self.movement_staged.get(key)
        if movement:
            (
                self.movement_position,
                self.movement_facing,
                self.movement_transition,
                self.movement_template,
            ) = movement
        else:
            self.movement_position = "center"
            self.movement_facing = None
            self.movement_transition = "move"
            self.movement_template = None
            self.dialogue_slot_key = None
            self.dialogue_speaker = self.char.person_name
            self.dialogue_text = ""
        slots = self.char.slots
        self.select_slot(slots[0].key if slots else None)

    def select_slot(self, key):
        self.slot_key = key
        emotion, self.blush = self.shown_value()
        self.pose = emotion.rpartition("_")[0]
        self.body_emotion = self.shown_value()
        self.hover = None
        self.hover_outfit = None
        self.update_preview()

    def choose(self, value):
        char = self.char
        slot = char.slot(self.slot_key)
        values = self.staged.setdefault(char.key, {})

        if value == (slot.value if slot else KEEP):
            values.pop(self.slot_key, None)
        else:
            values[self.slot_key] = value
        if not values:
            del self.staged[char.key]

        self.message = ""
        self.hover = None
        self.hover_outfit = None
        self.update_preview()

    def toggle_blush(self):
        self.blush = not self.blush
        value = self.value()
        if value != KEEP:
            self.choose((value[0], self.blush))

    def set_hover(self, value):
        self.hover = value
        self.update_preview()

    def set_outfit_hover(self, value):
        self.hover_outfit = value
        self.update_preview()

    def update_preview(self):
        values = {}
        for char in self.characters:
            body_preview = self.body_preview_for(char)
            staged = self.staged.get(char.key)
            if staged:
                key = self.slot_key if char.key == self.char_key and self.slot_key in staged else list(staged)[-1]
                value = staged[key]
                if value == KEEP:
                    slot = char.slot(key)
                    prev = self.beat.previous_slot(slot, char.tag, char.layer) if slot else None
                    value = prev.value if prev else char.live
                if char.is_live(key) and char.has(value, key):
                    outfit = self.outfit_staged.get(char.key, char.person.outfit)
                    body = char.person.body
                    if body_preview:
                        body, outfit, _emotion = body_preview
                    values[char.person_name] = value + (outfit, body)
            elif char.key in self.outfit_staged:
                values[char.person_name] = char.live + (
                    self.outfit_staged[char.key],
                    body_preview[0] if body_preview else char.person.body,
                )
            elif body_preview:
                values[char.person_name] = body_preview[2] + (
                    body_preview[1], body_preview[0]
                )
        if self.hover and self.char and self.char.is_live(self.slot_key):
            values[self.char.person_name] = self.hover + (
                self.outfit_staged.get(self.char.key, self.char.person.outfit),
                self.body_preview_for(self.char)[0]
                if self.body_preview_for(self.char)
                else self.char.person.body,
            )
        if self.hover_outfit and self.char:
            values[self.char.person_name] = self.shown_value() + (
                self.hover_outfit,
                self.body_preview_for(self.char)[0]
                if self.body_preview_for(self.char)
                else self.char.person.body,
            )
        set_preview(values)

    # Writing

    def cancel(self):
        self.staged = {}
        self.outfit_staged = {}
        self.body_staged = {}
        self.movement_staged = {}
        self.dialogue_staged = {}
        self.background_choice = None
        self.audio_staged = {}
        self.message = ""
        self.hover_outfit = None
        self.update_preview()

    def edits(self):
        return build_edits(
            self.beat,
            self.characters,
            self.staged,
            self.transition,
            self.background_choice,
            self.audio_staged,
            self.outfit_staged,
            self.body_staged,
            self.movement_staged,
            self.dialogue_staged,
        )

    def diff(self):
        """What `save` is going to change."""
        try:
            return diff_edits(self.beat.script, self.edits())
        except EditError as e:
            return [("!", self.beat.anchor.start, str(e))]

    def script_view(self, height, row_height, context):
        """(rows, adjustment, error) for showing the script in a viewport."""
        key = (
            self.place,
            repr(self.staged),
            repr(self.outfit_staged),
            repr(self.body_staged),
            repr(self.movement_staged),
            repr(self.dialogue_staged),
            self.background_choice,
            repr(self.audio_staged),
        )
        if self.view is None or self.view[0] != key:
            error = ""
            try:
                edits = self.edits()
            except EditError as e:
                edits, error = [], str(e)
            rows = script_rows(self.beat, edits, context)

            # Start at the current line. After a choice, only scroll if the change is out of sight.
            end = max(0, len(rows) * row_height - height)
            top = self.script_scroll.value if self.view and self.view[0][0] == self.place else end
            changed = [i for i, row in enumerate(rows) if row[0] != " "]
            if changed:
                top = max(top, (changed[-1] + 1) * row_height - height)
                top = min(top, changed[0] * row_height)
            self.script_scroll.step = 3 * row_height
            self.script_scroll.range = end
            self.script_scroll.value = min(max(top, 0), end)
            self.view = key, rows, error
        return self.view[1], self.script_scroll, self.view[2]

    def save(self):
        try:
            edits = self.edits()
            inverse = apply_edits(self.beat.script.filename, edits)
        except (EditError, OSError) as e:
            self.message = str(e)
            return False

        if inverse:
            self.undo_stack.append((self.beat.script.filename, inverse))
        self.message = "Saved."
        self.finish()
        return True

    def undo(self):
        filename, edits = self.undo_stack[-1]
        try:
            apply_edits(filename, edits)
        except (EditError, OSError) as e:
            self.message = str(e)
            return False

        self.undo_stack.pop()
        self.message = "Undone at {}:{}.".format(filename.rpartition("/")[2], edits[0][0])
        self.finish()
        return True

    def finish(self):
        self.staged = {}
        self.outfit_staged = {}
        self.body_staged = {}
        self.movement_staged = {}
        self.dialogue_staged = {}
        self.background_choice = None
        self.audio_staged = {}
        self.hover = None
        self.hover_outfit = None
        self.place = None
        set_preview({})


editor = Editor()


def start(time_loaded):
    """Called each time the script is loaded.

    Ren'Py keeps this module in memory when it reloads the script, so everything
    that refers to the old script has to be cleared here."""
    global loaded_at
    loaded_at = time_loaded

    Script.cache.clear()
    Script.written.clear()
    preview.clear()
    drawn.clear()
    Thumbnail.cache.clear()
    Thumbnail.crops.clear()
    editor.reset()
    editor.message = ""
    editor.undo_stack.clear()
    install_preview()
