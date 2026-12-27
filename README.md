# Student Transfer Expression Editor

To install: copy the `expr_editor` folder into `game/`.

To use: press F6 while in-game.

The editor has tabs for expressions, outfits, body operations, dialogues, backgrounds,
sounds, and music. Dialogues support narrator, character, and `think` lines. The
`Edit text` button opens the native text editor on macOS, Windows, or Linux when
available; the integrated textarea remains as a fallback. Body operations include direct body changes, separate morph begin/do/end
phases, possession, body swaps, cloning, and exspirit. Movement can place characters
at preset positions, change their facing, use an animated move transition, and load
custom ATL blocks from `game/expr_editor/movements/movement_*.rpy`. Each template
uses `show target:` as the character placeholder. Choices
are staged until Save, and are written to the current beat's script.

For more info, visit the TFGA thread.