# Interface design rules

The rules the labeling web app keeps, so a person learns each thing once. To change how something looks or works, change the rule here first, then the code. How to use each view is in [the feature pages](index.md#features).

Two words used below:

- A **chip** is a rounded button with a small picture and a name, like the ones in the bottom bar.
- A **pill** is a small rounded label inside a line of text, like "Confirmed" or "52%" (the machine's chance, orange when it is not confident).

Contents:

- [What the interface is for](#what-the-interface-is-for)
- [The same thing looks the same everywhere](#the-same-thing-looks-the-same-everywhere)
- [Words, errors and numbers](#words-errors-and-numbers)
- [Color](#color)
- [Typing](#typing)
- [Layout](#layout)
- [Dialogs, lists and forms](#dialogs-lists-and-forms)
- [Interaction and playback](#interaction-and-playback)

## What the interface is for

- Avatars are the main way to identify people, and names can be left blank. Until an avatar is cropped, a default picture that is easy to tell apart from the others is shown. Users crop the avatars from the picture themselves.
- Keyboard first. Most of the time, pressing Enter accepts the prediction. Every step can be undone.
- The day color scheme is the default.
- Clips that are hard to call do not get a separate view. Filter them out in Scenes with "Only to do". The Characters view starts with the least confident clips, so the wrong ones can be picked out, and the rest are confirmed with one key.
- When a clip is not similar to any known character, show "may be someone not seen before", and do not force a name onto it.
- **Label only the characters you want.** A user may want one character or several, and may change their mind halfway through. They should not be forced to name every line of the whole episode. Only the target characters get names. Everyone else is "Not a target". Target characters can be added or removed at any time, and existing labels stay valid. [HOW_IT_WORKS.md](HOW_IT_WORKS.md#target-characters-and-not-a-target) explains how it works.

## The same thing looks the same everywhere

- **Same action, same look, same words, same key**, wherever it appears. If a person has learned it in one place, they already know it in the next.
- **"Who is it" choices are chips.** A target character is a chip with its avatar, "Not a target" a chip with a red cross, which hints at its meaning without words, "New target" a chip with a person and a plus on the main color, so it stands out. A target's chip ends with a small red key for "low quality" (⇧ and its number); the words "Low quality" are in its hint, so the chips stay narrow. "Ignore line" is a chip with a crossed-out eye. They appear in the bottom bar, in Groups too, where they label the ticked lines (a group card does not repeat them), always in the same order (target characters, then "Not a target", "New target" and "Ignore line") and with the same keys shown on them: 1 to 9 for the first nine characters, Q for "Not a target", N for "New target", X for "Ignore line".
- **The machine's guess of who someone is** is always the same pill: a small avatar, "Closest" and the name, and the chance when there is one. It is used in the line lists, in the "Not a target" list, and at the top of each group.
- **Every key shown on the page is a key cap**, never a plain letter: right after a button's words, on chips, in hover hints, dialogs and messages.
- **A state or problem has one short label, and its explanation is in the label's hover hint.** The label uses the same words everywhere it appears, for example "No text to export" on the stage and in the lists. The long text is not shown next to it, and the same problem never shows up in two wordings.
- **One thing, one name.** The label for everyone else is called "Not a target" (「不是目标」) everywhere, and no character can take that name: typing it where a name is asked for is refused. Two buttons side by side must not start with the same word unless they do the same kind of thing.
- **Picking several uses tick boxes**, as in Groups, Export and the parts of an episode in Scenes. Picking one of a few uses a row of joined buttons, as in "Vocals only / Original sound". Picking several must never look like picking one.
- **A filter whose choices can be combined has one tick box per part, and each line is in exactly one part**, as in Scenes and Characters. Both use the same filter, one row that wraps, in the same order: "Confirmed" first, then "To do" (the lines counted in orange on their tab), then the rest. Only "To do" is ticked at first; after that the ticks are remembered, so they are still there after the app or the browser is restarted. Parts of one kind follow a box with the kind's name on the same line ("[To do]: [Not confident] [Confident]"); it ticks or clears all of them, and shows a dash when only some are ticked. Every kind has that box, "Optional" too (what it is for, helping the machine learn, is in its hint, so the name stays short): a kind shown only as a name, with no box, looked out of place next to the others. A kind has lines of its own, so a box after it does not read as one of its parts. A box with smaller boxes set in on the row below did not read as belonging together. A few fixed choices made of combinations ("Long lines / Skipped / All") covered only some of them, and their names read as if they did not overlap when they did.
- **Say what the person gets, not what the program does.** A title or note answers the person's question ("what is this for me, do I need it?"), for example the note under "Secondary subtitles", "only for you: it changes nothing in how lines are cut or who the machine thinks is speaking", not the program's own name for the file.
- **Every failed check says what to do next**, in steps a newcomer can follow, with links and the exact command. The steps are written once, where the check is listed (for the Hugging Face token: under "This machine"); other places that need them link there.
- **Each explanation lives in one place.** How the views fit together and how to go from the first label to the export is in the getting-started guide only, not again at the top of a view. An empty workspace shows the same "Add an episode" form as the dialog, not a page of its own; there it also lists every machine check with a tick, while the dialog shows only problems.
- **A hover hint says only what the screen does not already say.** It is for: what a short label means or why it is there ("Low quality", "No text to export"); what a button does when its words or icon alone do not say it (a button with only an icon, "Reference", "Cut again"); an action that cannot be seen and is not common knowledge (double-click; Shift+click to tick a run of boxes is common knowledge, so it gets no hint); and the full text of something cut short, such as a long file name. There is no hint that repeats the label in other words ("Undo" → "Undo the last step"), shows the name already written next to an avatar, or says "Press 1" next to a key cap that already shows it.
- **Everything that can be clicked reacts under the mouse**, so a person can tell it does something before clicking. A row in a list that selects a line or a character gets a light background on hover and keeps the normal arrow; the hand is kept for buttons, chips and tick boxes, which act on something.
- **A choice that labels the line shows it most clearly on hover**: under the mouse, a "who is it" chip or a guess on the left gets a solid border in the main color and a light shadow. The machine's top guess keeps its accent background (see [Color](#color)), so the hover look tells which one a click will pick.
- **The selected line looks the same in every list**: a border in a light main color, the accent background and a light shadow. Only the line is marked, not the box around it, such as a group's card.
- **Selecting and playing are kept apart.** In a list with tick boxes, the box selects and the rest of the row plays the line. The box takes the whole left end of the row, top to bottom, so it is easy to hit; only that part shows the hand and has its own hover color, so it is clear where it ends.

## Words, errors and numbers

- **Keep Chinese wording concise and formal**, matching the terms in [the glossary](HOW_IT_WORKS.md#glossary). Avoid chatty or spoken phrases such as 「这一句放不了」 or 「认不出」; write 「无法播放」 or 「无法识别」 instead.
- **Say each note once, in the part that owns it.** Never repeat the same warning or hint across a step bar, a log, a field title, a placeholder and a footer note (such as repeating "slowest step" or "leave blank to detect automatically" in several places). Keep each topic inside its own part of a form: subtitle discovery and embedded subtitle tracks belong in the subtitle section, not under the video path.
- **Every error or warning explains the cause and what to do next.** Never show a raw command line from FFmpeg, a bare HTTP error code, or a silent blank box when something fails to load (such as a waveform). State in plain words why it failed and how to fix it (for example, if a source video was moved, name the missing path and point to `avoc set-video` or re-adding the episode).
- **Show numbers that match what the person will actually get.** A character's duration in Characters and Export counts only confirmed clean lines that can be exported, never including lines marked "Low quality". When the same figure appears in two places (such as the character list and the character header), both use the exact same definition.
- **Never name a theme color in prose.** When a handle or border uses a theme color (`primary` is dark in day mode and white in night mode), describe it by role or shape ("the start and end handles", "the dashed original boundary"), never "the blue line".

## Color

The colors below are the theme's color names, set in `web/src/index.css`. Use these names rather than fixed colors.

- **A filled button in the main color** (`primary`) is the step the app suggests next: accept the machine's top guess (Enter), confirm the rest (Shift+Enter), save in a dialog, start an export. No button is filled only to stand out.
- **The accent background with a stronger border** marks the machine's top guess among the choices (on the left), the item that is selected now, and the button that is on in a row of joined buttons.
- Green means confirmed, orange means waiting to be checked, red means low quality. A dashed outline means the machine's guess, which may be wrong: its chance on a line, "Closest", "Maybe someone new", "Maybe missed", "Maybe low quality". A solid look is a fact: a person's label ("Confirmed", "Low quality", "Ignored") or a fixed rule ("Too short"). A tick box of Scenes or Characters has the look of the pill on its lines, so a box and the lines it lists are seen to belong together, but only when all its lines carry that one pill. A box whose lines carry several pills stays plain, as does the box of a whole kind: "To do" holds lines with different pills, so it must not look like "Not confident".

## Typing

- **No text box unless typing is the only way.** People pick characters by avatar, chip or key, not by typing names; there is no search box for characters.
- A character's name is typed in only two places, both the app's own dialogs, never the browser's: "New target", where it can be left blank, and "Name" / "Rename or merge" in the Characters view, which says before saving when the name typed merges two characters.
- **Every box for a file or folder path has a "Browse…" button right after it.** It opens the system's own file window in the nearest folder of the path already in the box that exists (so an export folder not made yet opens in the workspace), or else in the folder `avoc app` was started from. A default path is written in full, so the person sees where it goes. Pasting a path into the box still works. Files cannot be dragged in.

## Layout

- The top bar stays on one line and inside the window. As the window narrows, the least needed parts are left out whole rather than cut short: first the training note (it still shows while retraining), then the name "avoc" beside the logo and the word "Export" beside its icon. What belongs to one episode, such as its progress, is not in the top bar but in the summary at the top of Groups and Scenes. The buttons do not move off screen.
- **Each part fits the width of its own area, not of the window**, because the divider between the stage and the list can make either side narrow. When there is not enough room, parts wrap or move to a line of their own: text is never squeezed into a thin column, a name never shrinks to nothing, and nothing scrolls sideways.
- **A box is as wide as what it holds needs**, so there is no wide empty gap, for example between a name and its numbers.
- **The summary at the top of a list stays on screen while scrolling**, as in Groups and Scenes, where the episode, its progress, its counts and the filters stay at the top; in Scenes the stuck scene header sits right below them.
- **A list that covers all episodes shows which episode each line is from.**
- **A long list is one scroll, never pages**: paging through hundreds of lines is slow. The Characters view can hold thousands of lines, and drawing them all made each key press take about half a second (1,419 lines of Teio). So it draws only the lines near the screen; the scroll bar still covers the whole list, and each key press takes a few hundredths of a second. The cost: the browser's own find (Ctrl+F) only finds lines that are drawn. Groups does the same with its cards: episode 1 with no labels has 69 groups, and drawing them all made a key press or a tick take about 0.2 seconds; drawing only the cards near the screen, about 0.03 seconds. Scenes holds one episode, about 500 lines, and draws them all, but draws a line again only when it changes itself, so moving to the next line redraws two lines, not the episode.
- **A form is split into parts, each with a title**, as in Export and Add an episode. The title is short, dark and bold, with at most a few gray words after it ("optional", "ASS / SRT"). Under it come the box or buttons, then any explanation in gray, one size smaller. Longer reasons go in that gray text, never in brackets in the title. The space between parts is clearly bigger than the space inside one.
- Choices of the same kind sit together in one row.
- **The top bar holds only where to go and settings**: the episode, the views, language, colors, the guide and the shortcuts. Actions on lines live where the lines are labeled; "Undo" sits at the right end of the bottom bar, next to the choices it takes back, with the history button after it. The history opens as a panel over the page, not as a view of its own; its "Take back" and "Back to here" buttons show only on the step under the mouse, so the list stays quiet to read.
- **The page starts in the browser's language**, which may not be the person's. Until they pick one, the first page has a light line at the top, "界面语言 / Language: 中文 · English", written in both languages so it can be read whichever one is showing. Picking either, there or with the language button, keeps the choice and the line goes away. It is the only text on the page written in both languages.
- **A key press shows on the bottom bar**: the chip, "Low quality" or "Undo" that the key chose pulses once, so the eye sees which choice was made without looking at the keyboard. Only the bottom bar pulses, not the same choices on the left: one fixed place is easier to watch than several flashing at once. A grayed-out button does not pulse.
- A button that cannot be used yet is shown grayed out, not hidden, so nothing jumps when it becomes usable. For example, the chips in the bottom bar stay gray until a line is selected or ticked, and a group card keeps its "Select all" row, grayed out, once all its lines are labeled, so the cards below it do not leave a gap.
- **Lists do not move by themselves.** When the machine guesses again, a line already listed shows its new guess in place; lines join, leave or change places only when the person clicks "Update list", or ticks "Auto" to allow it. A line the person labeled moves at once, since they did it.
- A count is shown once, next to what it counts, not repeated on every button. The orange number of lines still to do is the one exception: it is on the Scenes tab for this episode and beside each episode in the episode menu, so a person can see which episodes need work. The Characters tab has its own: the lines the machine gave the target characters that no one has checked, in all episodes. Groups has none, because its lines are the ones counted on Scenes, and Export has nothing to do. Wherever it shows (the tabs, beside each character, the "To do" tick box), it has one look, the small orange pill, so it reads as the same number.
- A chance is never written as 100%: the machine is never certain, so 99.6% shows as 99%. Next to "Maybe someone new" no chance is shown, because it is a chance among the known characters only.
- Wherever percentages are listed, the page says once, in plain words, that they are the machine's probability; every percentage pill also says so in its hint. A line in "Maybe missed" shows only the chance of the character it may belong to: the chance of its current owner would mostly be the rest of 100%.
- Short messages show at the bottom, above the bottom bar; **while a dialog is open they show at the top of the window**, so they never cover its buttons.

## Dialogs, lists and forms

- **Anchor variable-height dialogs near the top**, not centered vertically (`top-[8vh]` instead of `top-1/2 -translate-y-1/2`). When a dialog holds collapsible groups or panels that open and close, centering shifts the whole dialog up and down and pulls the clicked row away from the pointer. Size result dialogs to fit long file names and a useful slice of the list (using window height rather than a cramped fixed pixel box).
- **Shorten long file names in the middle, never only at the end.** Anime file names put the group and title at the start and the episode number, language tag and file extension at the end (`[Group] Long Title - 01 [JPN].ass`). Cutting off the end hides the episode and language; keep both the start and the tail with `…` in the middle, and show the full name on hover.
- **Do not repeat the same button on every row of a list.** When every row has only one action (such as downloading a subtitle), make the whole row clickable, state the action once in the section title, and show a light hint on the row under the mouse or keyboard focus.
- **Group many search results into collapsible levels** (for example, by subtitle group or release). Start collapsed when there are several groups and many rows so all groups fit at a glance; start expanded when there is only one group or only a few rows.
- **Keep related controls together and keep everyday controls on screen.** Put a filter right next to the list it filters, not far above it. Put settings of the same kind side by side (for example, playback context padding next to playback speed). For a tool used during normal labeling, prefer a light, always-visible strip (such as the waveform under the video, with fine-tuning controls collapsed until needed) over a separate popup dialog.
- **Batch forms show what was matched and skip what is already done.** After picking a folder, list the matched videos right away. Leave episodes that are already imported (or partly added) out of the default selection, and allow picking a subset instead of forcing "all".
- **Never carry over a per-episode setting that silently breaks the next episode.** Settings that differ from episode to episode, such as subtitle offset, always start at automatic detection rather than reusing the last episode's value.
- **Keep single-episode, batch and command-line options in step.** When an option is added to one (such as auto-finding subtitles, skipping vocal separation or choosing a separate vocal file), wire it into the others too. Any "equivalent command" shown in a form is built live from the current form values, never written as a fixed string that falls behind.
- **Every button has one clear, repeatable effect.** Do not leave a separate trigger button that does nothing or unexpectedly changes results that were already loaded by an earlier step.

## Interaction and playback

- **Every user edit can be undone.** Any new editing action (such as trimming a clip's start/end or editing its text) must go through the same undo history and appear in the history panel, never write only to a side table.
- **Show clearly when an old label needs to be confirmed again.** When a line appears for review because of a newer change (such as an earlier "Not a target" made before a new target character was added, now listed under "Maybe missed"), explain why it is there and let Enter confirm the current choice instead of showing a plain green "Confirmed" pill and silently skipping it.
- **Never let background updates swallow a key press or hide an error.** An episode finishing in the background must not cause the person's next key press to fail silently, and a background notice must not overwrite an error message.
- **Keep the waveform playhead and drag preview predictable.** When a clip finishes playing, the playhead stops squarely on the right boundary. Dragging the end handle past the original end previews from the original end boundary so the newly added tail is heard right away; dragging the end handle earlier, or dragging the start handle, previews from the clip's start.

Code-level rules for implementing these (dialog grid overflow, undo and cache invalidation, revision conflicts and Chromium playback speed quirks) are in [CONTRIBUTING.md](CONTRIBUTING.md#common-web-pitfalls).
