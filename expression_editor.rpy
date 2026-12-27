# Expression Editor for Student Transfer. Press F6 in-game to open.
# Remove this folder to remove the mod.

python early in expression_editor:
    import time

    loaded_at = time.time()


init 100 python in expression_editor:
    import store
    from store import config, renpy

    # The name of this folder. If you rename it, change it here and below too.
    import expr_editor as core

    editor = core.editor

    # Settings #################################################################

    HOTKEY = ["K_F6"]

    # Used when a line has no `with` statement yet.
    editor.transition = "exchange"

    # The size of the expressions, and how many there are in a row: normal and
    # zoomed in. The panel is as wide as the normal size needs.
    THUMB = 60
    COLUMNS = 7
    ZOOM_COLUMNS = 4
    ZOOM_THUMB = COLUMNS * (THUMB + 8) // ZOOM_COLUMNS - 8

    PANEL_WIDTH = COLUMNS * (THUMB + 8) + 36

    # Docking ##################################################################

    # The space for the game when docked, and below it for the script.
    DOCK_ZOOM = (config.screen_width - PANEL_WIDTH) / float(config.screen_width)
    GAME_WIDTH = config.screen_width - PANEL_WIDTH
    GAME_HEIGHT = int(config.screen_height * DOCK_ZOOM)

    # The script: the height of a line, and how many lines before the current
    # beat can be scrolled to.
    ROW = 17
    CONTEXT = 40

    ROW_COLORS = {"before": "#6f7686", "beat": "#d8dce6", "line": "#ffffff"}
    ROW_BACKGROUNDS = {"-": "#402226", "+": "#1e3a29"}

    # The panel has a layer of its own, above the game, so that the game can be
    # made smaller without it.
    LAYER = "expression_editor"

    def is_docked():
        return editor.active and editor.docked and renpy.get_screen("expression_editor") is not None

    def backdrop(d):
        """Fills the space around the game. For the lowest layer."""
        return store.Fixed(store.Solid("#0c0e13"), d) if is_docked() else d

    def beside_panel(d):
        """Shows `d`, a picture of the whole game, in the space next to the panel.

        This goes around the finished picture. The layers of the game, with their
        cameras, animations and transitions, are inside it and do not change."""
        if not is_docked():
            return d

        return store.Fixed(
            store.Transform(
                d,
                zoom=DOCK_ZOOM,
                xpos=0 if editor.side else PANEL_WIDTH,
                ypos=0,
                xanchor=0,
                yanchor=0,
            )
        )

    # Thumbnails ###############################################################

    def head_crop(look, body_name, pose_name, pose):
        """The square of the sprite that has the face in it."""
        crops = core.Thumbnail.crops
        key = body_name, pose_name
        if key not in crops:
            # Some faces have stray pixels or marks outside the face, so look at
            # a few of them and ignore what is nearly transparent.
            rects = []
            for name in sorted(pose.faces)[:5]:
                img = pose.select_face_img(name, False, look.outfit, look.accessories)
                if img:
                    rects.append(tuple(renpy.load_surface(img).get_bounding_rect(100)))
            x, y, w, h = min(rects, key=lambda r: r[2] * r[3])
            size = max(16, int(max(w, h) * 1.8))
            crops[key] = (int(x + w / 2 - size / 2), int(y + h / 2 - size * 0.55), size, size)
        return crops[key]

    def thumbnail(look, emotion, blush, size):
        cache = core.Thumbnail.cache
        # Made in real pixels, otherwise a large window would stretch and blur them.
        pixels = max(1, int(round(size * renpy.get_physical_size()[0] / float(config.screen_width))))
        key = look.body, look.outfit, tuple(sorted(look.accessories)), emotion, blush, size, pixels
        if key not in cache:
            cache[key] = core.Thumbnail(size, renpy.partial(thumbnail_image, look, emotion, blush, size, pixels))
        return cache[key]

    def thumbnail_image(look, emotion, blush, size, pixels):
        body_name = look.body.replace("Ghost", "")
        body = store.bodies[body_name]
        pose, images = body.get_pose_and_images(emotion, blush, look, fatal=False)
        x, y, w, h = head_crop(look, body_name, emotion.rpartition("_")[0], pose)

        # Put together at full size and then scaled, like the sprites themselves.
        # Scaling the parts separately shows the seams between them.
        parts = []
        for i in images:
            parts += [(-x, -y), i]
        im = renpy.display.im
        rv = im.Scale(im.Composite((w, h), *parts), pixels, pixels)
        if pose.direction is core.FacingLeft:
            rv = im.Flip(rv, horizontal=True)
        return store.Transform(rv, zoom=size / float(pixels))

    def background_thumbnail(name, size):
        cache = core.Thumbnail.cache
        pixels = max(1, int(round(size * renpy.get_physical_size()[0] / float(config.screen_width))))
        key = "background", name, size, pixels
        if key not in cache:
            cache[key] = core.Thumbnail(size, renpy.partial(background_thumbnail_image, name, size, pixels))
        return cache[key]

    def background_thumbnail_image(name, size, pixels):
        image = renpy.get_registered_image(tuple(name.split()))
        if isinstance(image, renpy.display.im.Image):
            rv = renpy.display.im.Scale(image, pixels, pixels)
        else:
            rv = store.Transform(image, xysize=(pixels, pixels))
        return store.Transform(rv, zoom=size / float(pixels))

    def slot_text(char, slot):
        value = editor.value(char, slot.key)
        return "no change" if value == core.KEEP else core.value_text(value)

    DIFF_COLORS = {"-": "#ff8f8f", "+": "#8fe39a", "!": "#ffd479"}

    # Actions ##################################################################

    def refresh():
        editor.sync()
        renpy.restart_interaction()

    def toggle():
        if renpy.context()._menu or store.main_menu:
            return
        editor.toggle()
        refresh()

    def do(method, *args):
        getattr(editor, method)(*args)
        renpy.restart_interaction()

    def flip_side():
        editor.side = 1.0 - editor.side
        renpy.restart_interaction()

    def replay():
        """Runs everything since the previous line of dialogue again."""
        editor.finish()
        renpy.rollback(force=True, checkpoints=0, greedy=True, abnormal=False)

    def save():
        if editor.save():
            replay()
        renpy.restart_interaction()

    def undo():
        if editor.undo():
            replay()
        renpy.restart_interaction()

    if config.developer:
        core.start(loaded_at)
        config.keymap["expression_editor"] = HOTKEY
        config.underlay.append(renpy.Keymap(expression_editor=toggle))
        config.start_interact_callbacks.append(editor.sync)
        # None is everything in config.layers together.
        for i in [None] + config.bottom_layers + config.top_layers:
            config.layer_transforms[i] = list(config.layer_transforms.get(i, ())) + [beside_panel]
        config.layer_transforms[(config.bottom_layers + [None])[0]].append(backdrop)
        config.top_layers.append(LAYER)
        config.context_clear_layers.append(LAYER)
        config.overlay_screens.append("expression_editor")

    # Never part of a release.
    store.build.classify("game/expr_editor/**", None)


style exed_frame is default:
    background "#1b1e26f2"
    padding (12, 10)

style exed_text is default:
    font "DejaVuSans.ttf"
    size 14
    color "#d8dce6"
    outlines []

style exed_button is default:
    background "#2b303d"
    hover_background "#3d4559"
    selected_background "#3f6fb5"
    insensitive_background "#22252e"
    padding (8, 4)

style exed_button_text is exed_text:
    insensitive_color "#666c7a"
    selected_color "#ffffff"

style exed_input is exed_text:
    size 12

style exed_vscrollbar is default:
    xsize 8
    yfill True
    bar_vertical True
    bar_invert True
    base_bar "#2b303d"
    thumb "#59627a"
    unscrollable "hide"


screen expression_editor():
    layer "expression_editor"
    zorder 1000

    $ ee = expression_editor
    $ editor = ee.editor

    if editor.active and config.skipping:
        use expression_editor_skipping(ee, editor)

    elif editor.active:
        # Skipping can stop halfway an interaction.
        if editor.place is None and not renpy.predicting():
            $ editor.sync()

        # Unsaved choices belong to this line, so do not let it advance.
        if editor.staged:
            button:
                style "empty"
                xysize (config.screen_width, config.screen_height)
                keyboard_focus False
                action NullAction()
            for i in ("dismiss", "rollback", "rollforward", "skip", "toggle_skip", "fast_skip"):
                key i action NullAction()

        $ char = editor.char
        $ poses = char.poses(editor.slot_key) if char else {}

        frame:
            style_prefix "exed"
            style "exed_frame"
            xsize ee.PANEL_WIDTH
            ysize (config.screen_height if editor.docked else 560)
            xalign editor.side
            modal True

            # The grid in the center gets all the height the rest leaves over.
            side "t c b":
                spacing 8
                xfill True

                vbox:
                    spacing 6

                    fixed:
                        ysize 28
                        if editor.beat:
                            text "[editor.beat.script.path.replace(chr(92), '/').rpartition('/')[2]!q]:[editor.beat.anchor.start]" yalign 0.5
                        else:
                            text "Expression Editor" yalign 0.5
                        hbox:
                            xalign 1.0
                            spacing 6
                            textbutton "Dock" action ToggleField(editor, "docked")
                            textbutton "Zoom" action ToggleField(editor, "zoomed")
                            textbutton "Move" action Function(ee.flip_side)
                            textbutton "Close" action Function(ee.do, "toggle") sensitive (not editor.has_staged())

                    hbox:
                        box_wrap True
                        spacing 4
                        box_wrap_spacing 6
                        textbutton "Expressions" action Function(ee.do, "select_mode", "expressions") selected editor.mode == "expressions"
                        textbutton "Outfits" action Function(ee.do, "select_mode", "outfits") selected editor.mode == "outfits"
                        textbutton "Body" action Function(ee.do, "select_mode", "body") selected editor.mode == "body"
                        textbutton "Movement" action Function(ee.do, "select_mode", "movement") selected editor.mode == "movement"
                        textbutton "Dialogues" action Function(ee.do, "select_mode", "dialogues") selected editor.mode == "dialogues"
                        textbutton "Background" action Function(ee.do, "select_mode", "background") selected editor.mode == "background"
                        textbutton "Sound" action Function(ee.do, "select_mode", "sound") selected editor.mode == "sound"
                        textbutton "Music" action Function(ee.do, "select_mode", "music") selected editor.mode == "music"

                    if editor.error:
                        text "[editor.error!q]"
                    elif editor.mode == "expressions" and not char:
                        text "There are no characters on screen."
                    elif editor.mode == "expressions":
                        use expression_editor_character(ee, editor, char, poses)
                    elif editor.mode == "outfits" and not char:
                        text "There are no characters on screen."
                    elif editor.mode == "outfits":
                        use expression_editor_outfits(ee, editor, char)
                    elif editor.mode == "body" and not char:
                        text "There are no characters on screen."
                    elif editor.mode == "body":
                        null
                    elif editor.mode == "movement" and not char:
                        text "There are no characters on screen."
                    elif editor.mode == "movement":
                        null
                    elif editor.mode == "dialogues":
                        null
                    elif editor.mode == "background":
                        use expression_editor_background(ee, editor)
                    else:
                        use expression_editor_audio(ee, editor, editor.mode)

                # Fills the space, so the buttons below stay in place.
                fixed:
                    if editor.mode == "body" and char:
                        use expression_editor_body(ee, editor, char)
                    elif editor.mode == "movement" and char:
                        use expression_editor_movement(ee, editor, char)
                    elif editor.mode == "dialogues":
                        use expression_editor_dialogues(ee, editor)
                    elif editor.mode == "expressions" and char and editor.pose in poses:
                        use expression_editor_grid(ee, editor, char, poses[editor.pose])
                    elif editor.mode == "outfits" and char:
                        use expression_editor_outfits_grid(ee, editor, char)
                    elif editor.mode == "background":
                        use expression_editor_background_grid(ee, editor)
                    elif editor.mode in ("sound", "music"):
                        use expression_editor_audio_grid(ee, editor, editor.mode)

                vbox:
                    spacing 6

                    if editor.has_staged() and not editor.docked:
                        use expression_editor_diff(ee, editor.diff())

                    if editor.message:
                        text "[editor.message!q]" color "#ffd479"

                    hbox:
                        spacing 6
                        textbutton "Save" action Function(ee.save) sensitive editor.has_staged()
                        textbutton "Cancel" action Function(ee.do, "cancel") sensitive editor.has_staged()
                        textbutton "Undo" action Function(ee.undo) sensitive bool(editor.undo_stack and not editor.has_staged())
                        textbutton "Replay" action Function(ee.replay) sensitive (not editor.has_staged())

        if editor.docked:
            use expression_editor_script(ee, editor)


# Shown while skipping, to not slow it down.
screen expression_editor_skipping(ee, editor):
    style_prefix "exed"

    frame:
        style "exed_frame"
        xsize ee.PANEL_WIDTH
        ysize (config.screen_height if editor.docked else 560)
        xalign editor.side
        text "Skipping..."


# The script up to the current line, below the docked game. Includes the diff.
screen expression_editor_script(ee, editor):
    style_prefix "exed"

    frame:
        style "empty"
        background "#11131a"
        padding (8, 8)
        xysize (ee.GAME_WIDTH, config.screen_height - ee.GAME_HEIGHT)
        xpos (0 if editor.side else ee.PANEL_WIDTH)
        ypos ee.GAME_HEIGHT
        modal True

        if editor.beat:
            # Only draws the lines that are in view.
            vpgrid:
                cols 1
                yadjustment editor.script_view(config.screen_height - ee.GAME_HEIGHT - 16, ee.ROW, ee.CONTEXT)[1]
                mousewheel True
                scrollbars "vertical"

                for sign, number, code, part in editor.view[1]:
                    fixed:
                        ysize ee.ROW
                        if sign != " ":
                            add Solid(ee.ROW_BACKGROUNDS[sign])
                            text sign size 12 color ee.DIFF_COLORS[sign] xpos 42 yalign 0.5
                        elif part == "line":
                            add Solid("#263349")
                        text "[number]" size 11 color "#59627a" xpos 34 xanchor 1.0 yalign 0.5
                        text "[code!q]":
                            size 12
                            xpos 56
                            yalign 0.5
                            layout "nobreak"
                            color ee.DIFF_COLORS.get(sign, ee.ROW_COLORS[part])

            if editor.view[2]:
                text "[editor.view[2]!q]" color "#ffd479" align (0.5, 1.0)


# The lines that Save is going to change.
screen expression_editor_diff(ee, lines):
    style_prefix "exed"

    frame:
        style "empty"
        background "#11131a"
        padding (6, 4)
        xfill True
        ysize 90

        viewport:
            mousewheel True
            draggable True
            scrollbars "vertical"

            vbox:
                for sign, number, code in lines:
                    text "[number] [sign] [code!q]":
                        size 12
                        color ee.DIFF_COLORS[sign]


screen expression_editor_character(ee, editor, char, poses):
    style_prefix "exed"

    $ value = editor.value()

    # Characters. An asterisk marks unsaved choices.
    hbox:
        box_wrap True
        spacing 4
        box_wrap_spacing 4
        for i in editor.characters:
            textbutton "[i.label!q]" + ("*" if i.key in editor.staged else ""):
                action Function(ee.do, "select", i.key)
                selected i is char

    # The places in the script where this character's expression is set.
    if len(char.slots) > 1:
        hbox:
            box_wrap True
            spacing 4
            box_wrap_spacing 4
            for i in char.slots:
                textbutton "[char.slot_label(i)!q]: " + ee.slot_text(char, i):
                    action Function(ee.do, "select_slot", i.key)
                    selected i.key == editor.slot_key

    hbox:
        spacing 4
        textbutton "No change":
            action Function(ee.do, "choose", ee.core.KEEP)
            selected value == ee.core.KEEP
            sensitive char.can_keep(editor.slot_key)
        textbutton "Blush":
            action Function(ee.do, "toggle_blush")
            selected editor.blush
        for i in poses:
            textbutton i:
                action SetField(editor, "pose", i)
                selected i == editor.pose

    if not char.is_live(editor.slot_key):
        if poses:
            text "The body of this character changes after this point. There is no live preview." color "#ffd479"
        else:
            text "The body of this character changes after this point, and the script does not tell which one it was before." color "#ffd479"

    if char.swap_warning:
        text "The running animation will still change this expression by itself." color "#ffd479"


screen expression_editor_outfits(ee, editor, char):
    style_prefix "exed"

    hbox:
        box_wrap True
        spacing 4
        box_wrap_spacing 4
        for i in editor.characters:
            textbutton "[i.label!q]" + ("*" if i.key in editor.outfit_staged else ""):
                action Function(ee.do, "select", i.key)
                selected i is char

    hbox:
        spacing 4
        textbutton "No change":
            action Function(ee.do, "choose_outfit", editor.outfit_original(char))
            selected editor.outfit_value(char) == editor.outfit_original(char)

    text "Current: " + editor.outfit_value(char)


screen expression_editor_body(ee, editor, char):
    style_prefix "exed"

    viewport:
        xfill True
        yfill True
        mousewheel True
        draggable True
        scrollbars "vertical"

        vbox:
            spacing 8

            text "Characters"
            hbox:
                box_wrap True
                spacing 4
                box_wrap_spacing 4
                for i in editor.characters:
                    textbutton "[i.label!q]" + ("*" if editor.body_staged_for(i) else ""):
                        action Function(ee.do, "select", i.key)
                        selected i is char

            text "Operation"
            hbox:
                box_wrap True
                spacing 4
                box_wrap_spacing 4
                for operation in (
                    "body", "morph begin", "morph do", "morph end",
                    "possess", "swap", "clone", "exspirit"
                ):
                    textbutton operation.capitalize():
                        action Function(ee.do, "choose_body_operation", operation)
                        selected editor.body_operation == operation

            text "Current body: " + char.person.body

            if editor.body_operation in ("body", "morph begin"):
                text "Target body: " + (editor.body_name or "none")
                text "Outfits"
                hbox:
                    box_wrap True
                    spacing 4
                    box_wrap_spacing 4
                    for i in editor.body_outfits():
                        textbutton i:
                            action Function(ee.do, "choose_body_outfit", i)
                            selected editor.body_outfit == i

                text "Expressions"
                hbox:
                    box_wrap True
                    spacing 4
                    box_wrap_spacing 4
                    for i in editor.body_emotions():
                        textbutton i:
                            action Function(ee.do, "choose_body_emotion", i)
                            selected editor.body_emotion and editor.body_emotion[0] == i
            elif editor.body_operation not in ("exspirit", "morph do", "morph end"):
                text "Target person: " + (editor.body_target or "none")
            elif editor.body_operation == "exspirit":
                text "Expression: " + (ee.core.value_text(editor.body_emotion) if editor.body_emotion else "none")

            if editor.body_choices():
                text ("Bodies" if editor.body_operation in ("body", "morph begin") else "Targets")
                hbox:
                    box_wrap True
                    spacing 4
                    box_wrap_spacing 4
                    for i in editor.body_choices():
                        textbutton i:
                            if editor.body_operation in ("body", "morph begin"):
                                action Function(ee.do, "choose_body_name", i)
                            else:
                                action Function(ee.do, "choose_body_target", i)
                            selected editor.body_selected(i)

            hbox:
                spacing 4
                textbutton "Apply":
                    action Function(ee.do, "stage_body")
                    sensitive (
                        editor.body_emotion is not None
                        and (
                            (
                                editor.body_operation in ("body", "morph begin")
                                and editor.body_outfit is not None
                            )
                            or editor.body_operation in ("morph do", "morph end")
                            or editor.body_operation == "exspirit"
                            or editor.body_target is not None
                        )
                    )
                textbutton "No change":
                    action Function(ee.do, "clear_body")
                    sensitive editor.body_staged_for(char)


screen expression_editor_movement(ee, editor, char):
    style_prefix "exed"

    viewport:
        xfill True
        yfill True
        mousewheel True
        draggable True
        scrollbars "vertical"

        vbox:
            spacing 8

            text "Characters"
            hbox:
                box_wrap True
                spacing 4
                box_wrap_spacing 4
                for i in editor.characters:
                    textbutton "[i.label!q]" + ("*" if editor.movement_staged_for(i) else ""):
                        action Function(ee.do, "select", i.key)
                        selected i is char

            text "Position"
            hbox:
                box_wrap True
                spacing 4
                box_wrap_spacing 4
                for i in editor.movement_choices():
                    textbutton i:
                        action Function(ee.do, "choose_movement_position", i)
                        selected editor.movement_position == i

            text "Facing"
            hbox:
                spacing 4
                textbutton "Keep":
                    action Function(ee.do, "choose_movement_facing", None)
                    selected editor.movement_facing is None
                textbutton "Face left":
                    action Function(ee.do, "choose_movement_facing", "faceleft")
                    selected editor.movement_facing == "faceleft"
                textbutton "Face right":
                    action Function(ee.do, "choose_movement_facing", "faceright")
                    selected editor.movement_facing == "faceright"

            text "Custom movement"
            hbox:
                box_wrap True
                spacing 4
                box_wrap_spacing 4
                textbutton "None":
                    action Function(ee.do, "choose_movement_template", None)
                    selected editor.movement_template is None
                for i in editor.movement_template_names():
                    textbutton i:
                        action Function(ee.do, "choose_movement_template", i)
                        selected editor.movement_template == i

            text "Transition"
            hbox:
                spacing 4
                textbutton "Instant":
                    action Function(ee.do, "choose_movement_transition", None)
                    selected editor.movement_transition is None
                textbutton "Move":
                    action Function(ee.do, "choose_movement_transition", "move")
                    selected editor.movement_transition == "move"

            hbox:
                spacing 4
                textbutton "Apply":
                    action Function(ee.do, "stage_movement")
                textbutton "No change":
                    action Function(ee.do, "clear_movement")
                    sensitive editor.movement_staged_for(char)


screen expression_editor_dialogues(ee, editor):
    style_prefix "exed"

    viewport:
        xfill True
        yfill True
        mousewheel True
        draggable True
        scrollbars "vertical"

        vbox:
            spacing 8

            text "Dialogues"
            hbox:
                box_wrap True
                spacing 4
                box_wrap_spacing 4
                textbutton "New":
                    action Function(ee.do, "select_dialogue", None)
                    selected editor.dialogue_slot_key is None
                for i in editor.dialogue_slots():
                    textbutton "[editor.dialogue_speaker_label(i.speaker)!q]: [i.text!q]" + ("*" if editor.dialogue_staged_for(i.key) else ""):
                        action Function(ee.do, "select_dialogue", i.key)
                        selected editor.dialogue_slot_key == i.key

            text "Speaker"
            hbox:
                box_wrap True
                spacing 4
                box_wrap_spacing 4
                for i in editor.dialogue_speaker_choices():
                    textbutton ("Narrator" if i is None else editor.dialogue_speaker_label(i)):
                        action Function(ee.do, "choose_dialogue_speaker", i)
                        selected editor.dialogue_speaker == i

            text "Text"
            textbutton "Edit text":
                action Function(ee.do, "open_native_dialogue_editor")
            input:
                value FieldInputValue(editor, "dialogue_text")
                xfill True
                xmaximum ee.PANEL_WIDTH - 24
                yminimum 120
                multiline True
                arrowkeys True
                copypaste True
                layout "tex"

            hbox:
                spacing 4
                textbutton "Apply":
                    action Function(ee.do, "stage_dialogue")
                    sensitive editor.dialogue_text.strip()
                textbutton "Delete":
                    action Function(ee.do, "delete_dialogue")
                    sensitive editor.dialogue_slot_key is not None
                textbutton "No change":
                    action Function(ee.do, "clear_dialogue")
                    sensitive editor.dialogue_staged_for(editor.dialogue_slot_key)


screen expression_editor_background(ee, editor):
    style_prefix "exed"

    text "Current: " + (editor.background_value() or "none")

    hbox:
        spacing 4
        textbutton "No change":
            action Function(ee.do, "choose_background", None)
            selected editor.background_choice is None


screen expression_editor_background_grid(ee, editor):
    style_prefix "exed"

    $ value = editor.background_value()
    $ size = ee.ZOOM_THUMB if editor.zoomed else ee.THUMB

    vpgrid:
        cols (ee.ZOOM_COLUMNS if editor.zoomed else ee.COLUMNS)
        spacing 4
        mousewheel True
        draggable False
        scrollbars "vertical"
        for i in editor.backgrounds():
            button:
                padding (2, 2)
                xysize (size + 4, size + 70)
                action Function(ee.do, "choose_background", i)
                selected value == i
                vbox:
                    spacing 2
                    add ee.background_thumbnail(i, size)
                    text i:
                        size 10
                        xmaximum size + 4
                        text_align 0.5
                        xalign 0.5
                        outlines [(1, "#000", 0, 0)]


screen expression_editor_audio(ee, editor, channel):
    style_prefix "exed"

    $ slots = editor.audio_slots(channel)

    hbox:
        box_wrap True
        spacing 4
        box_wrap_spacing 4
        for i, slot in enumerate(slots):
            textbutton ("Play " + str(i + 1)):
                action Function(ee.do, "select_audio_slot", slot.key)
                selected editor.audio_slot_key == slot.key
        textbutton "New":
            action Function(ee.do, "select_audio_slot", None)
            selected editor.audio_slot_key is None

    text "Current: " + (editor.audio_value() if editor.audio_value() != ee.core.KEEP else "none"):
        xsize ee.PANEL_WIDTH - 24
        layout "tex"
        language "anywhere"

    hbox:
        spacing 4
        textbutton "No change":
            action Function(ee.do, "choose_audio", None)
            selected (channel, editor.audio_slot_key) not in editor.audio_staged


screen expression_editor_audio_grid(ee, editor, channel):
    style_prefix "exed"

    $ value = editor.audio_value()

    viewport:
        mousewheel True
        draggable False
        scrollbars "vertical"
        vbox:
            spacing 4
            for row in editor.audio_rows(ee.COLUMNS):
                hbox:
                    spacing 4
                    for label, expression in row:
                        button:
                            xsize ee.THUMB + 4
                            yminimum 54
                            padding (2, 2)
                            action Function(ee.do, "choose_audio", expression)
                            selected value == expression
                            text label:
                                size 11
                                xsize ee.THUMB
                                layout "tex"
                                language "anywhere"
                                text_align 0.5
                                xalign 0.5
                                yalign 0.5


screen expression_editor_grid(ee, editor, char, emotions):
    style_prefix "exed"

    $ shown = editor.shown_value()
    $ look = editor.look(char)
    $ size = ee.ZOOM_THUMB if editor.zoomed else ee.THUMB

    vpgrid:
        cols (ee.ZOOM_COLUMNS if editor.zoomed else ee.COLUMNS)
        spacing 4
        mousewheel True
        draggable False
        scrollbars "vertical"
        for i in emotions:
            button:
                padding (2, 2)
                xysize (size + 4, size + 4)
                action Function(ee.do, "choose", (i, editor.blush))
                hovered Function(editor.set_hover, (i, editor.blush), _update_screens=False)
                unhovered Function(editor.set_hover, None, _update_screens=False)
                selected shown[0] == i
                add ee.thumbnail(look, i, editor.blush, size)
                text i.rpartition("_")[2] size (16 if editor.zoomed else 12) align (1.0, 1.0) outlines [(2, "#000", 0, 0)]


screen expression_editor_outfits_grid(ee, editor, char):
    style_prefix "exed"

    $ shown = editor.shown_value()
    $ look = editor.look(char)
    $ size = ee.ZOOM_THUMB if editor.zoomed else ee.THUMB

    vpgrid:
        cols (ee.ZOOM_COLUMNS if editor.zoomed else ee.COLUMNS)
        spacing 4
        mousewheel True
        draggable False
        scrollbars "vertical"
        for i in editor.outfits(char):
            $ outfit_look = ee.core.Look(look.body, i)
            $ outfit_look.accessories = set(look.accessories)
            button:
                padding (2, 2)
                xysize (size + 4, size + 70)
                action Function(ee.do, "choose_outfit", i)
                hovered Function(editor.set_outfit_hover, i, _update_screens=False)
                unhovered Function(editor.set_outfit_hover, None, _update_screens=False)
                selected editor.outfit_value(char) == i
                vbox:
                    spacing 2
                    add ee.thumbnail(outfit_look, shown[0], shown[1], size)
                    text i:
                        size 10
                        xmaximum size + 4
                        text_align 0.5
                        xalign 0.5
                        outlines [(1, "#000", 0, 0)]
