# Student Transfer Scenario Editor

The Scenario Editor is an in-game tool for building and changing scenes without
editing Ren'Py source code by hand. It is intended for scenario creators who want
to stage characters, dialogue, movement, audio, and backgrounds while the game is
running.

## Installation

Copy the `scenario_editor` folder into the game's `game/` directory.

## Opening the editor

Press **F6** while playing. The editor is available only in developer mode.

The editor has two layout modes:

- **Dock**: keeps the game visible on one side and the current script below it.
- **Move**: moves the editor panel to the opposite side.
- **Zoom**: increases the size of thumbnails and option buttons.
- **Close**: closes the editor when there are no staged changes.

## How changes work

The editor works on the current beat: the statements between the previous dialogue
line and the line currently on screen.

- Choices are staged in the panel and are not written to disk immediately.
- **Save** writes the staged changes to the current `.rpy` file and reloads the
  affected beat.
- **Cancel** removes all staged changes without saving.
- **Undo** restores the previous saved edit.
- **Replay** runs the current beat again.
- An asterisk next to a character or dialogue indicates that it has staged changes.

The script preview shows additions and removals before Save. The editor creates a
backup of the original script before the first edit in a session.

## Expressions

Use **Expressions** to change a character's face or pose.

- Select a character on screen.
- Select a script slot when the character has more than one expression point.
- Choose **No change** to keep the existing expression.
- Choose **Blush** to toggle the blush state.
- Select a pose and an expression thumbnail.
- Hover over a thumbnail to preview it.

The editor only lists expressions that exist for the selected character body and
outfit.

## Outfits

Use **Outfits** to change the clothing of a character.

- Select a character.
- Choose **No change** to keep the current outfit.
- Select one of the available outfits.
- Hover over an outfit to preview it.

Outfits are filtered by the character's current body and expression. The editor
writes an `outfit` command for the selected character.

## Body

Use **Body** to change bodies or run the game's body-transition commands.

### Direct body change

**Body** changes a character to a selected body and outfit immediately.

### Morph

The morph controls are split into separate phases:

- **Morph begin**: starts the morph and sets the target body, outfit, and expression.
- **Morph do**: advances the morph animation.
- **Morph end**: finishes the morph.

This separation lets the scenario author add dialogue between the phases.

### Possess

**Possess** makes one character possess another character's body. The editor
automatically inserts the required `exspirit` command before `possess`.

### Swap

**Swap** exchanges the bodies of two characters and uses the selected expressions
for each character.

### Clone

**Clone** copies the target character's body and outfit to the selected character.

### Exspirit

**Exspirit** removes the selected character's spirit from its body and shows the
configured spirit expression.

## Movement

Use **Movement** to place and animate characters.

### Position

Choose one of these preset positions:

- Left
- Center left
- Center
- Center right
- Right

### Facing

Choose:

- Keep
- Face left
- Face right

### Custom movement

The editor loads custom ATL blocks from:

```text
game/scenario_editor/movements/movement_*.rpy
```

Each movement file is a valid Ren'Py label containing a `show target:` block.
The editor replaces `target` with the selected character.

Example:

```renpy
label movement_shake:
    show target:
        ease 0.1 xpos 0.41
        pause 0.05
        ease 0.1 xpos 0.40
        pause 2.5
        repeat
```

The movement name shown in the editor is the part after `movement_`. For example,
`movement_shake.rpy` appears as **shake**.

The file `_target.rpy` defines a placeholder image so the movement files can be
compiled and edited as normal Ren'Py source.

### Transition

- **Instant** inserts the movement without a `with` transition.
- **Move** adds `with move`.

## Dialogues

Use **Dialogues** to create, edit, and delete dialogue lines in the current beat.

### Creating a dialogue

1. Select **New**.
2. Choose a speaker:
   - **Narrator**
   - **Think**
   - A character on screen
3. Enter the text.
4. Select **Apply**.

### Editing a dialogue

1. Select an existing dialogue.
2. Change the speaker or text.
3. Select **Apply**.

### Deleting a dialogue

Select an existing dialogue and choose **Delete**.

The text editor:

- Supports multiple lines and automatic wrapping.
- Starts the cursor at the end.
- Allows mouse placement and text selection.
- Supports copy, cut, paste, and keyboard selection.
- Has an **Edit text** button that opens a native text window on macOS, Windows,
  or Linux when a native editor is available.

The integrated textarea remains available as a fallback.

## Background

Use **Background** to change the current background image.

- Choose **No change** to keep the current background.
- Select a background thumbnail to stage a scene change.

## Sound and Music

Use **Sound** or **Music** to change audio.

- Select an existing play slot or choose **New**.
- Choose **No change** to remove the staged change.
- Select a sound or music choice from the list.

The editor discovers files from the `sfx/` and `music/` directories and also
recognizes configured audio aliases.

## Script and backups

The editor writes changes to the current `.rpy` source file and updates the running
script. If the source file was changed outside the game, reload the script before
editing.

Before the first edit in a session, the editor saves a backup in:

```text
<savedir>/scenario_editor_backups/
```

## Notes

- The editor is intended for developer mode.
- Morph, possession, and body swap commands have specific animation requirements.
- Custom movement files must use `show target:` and valid Ren'Py ATL syntax.
- The native text editor is optional; the integrated textarea always remains
  available.

