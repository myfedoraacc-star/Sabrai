# sabr

Recite the Quran from memory in your terminal and see which words slipped.
After the install everything runs on your computer: no account, and your voice is not saved or sent anywhere.

## Install

    ./install.sh
    sabr

Needs Linux, kitty (or Ghostty, not tested), Python 3 and a recorder (`parec` or `arecord`, usually already there).
The installer downloads a 76 MB speech model once. Run it again to update.

## Use

Type a surah name, a number, or `2:255`, then press enter and recite. Pause for about a second and your words are judged.

- White: right
- Amber, dotted line: a letter or two differs, so check it yourself
- Red, solid line: missed or wrong
- Gold: where you are now

While reciting: `s` (or space) start or pause listening, `h` hide or show the text, `p` peek at a word, `←` `→` next or previous ayah,
`r` restart, `esc` finish. In the surah list: `tab` finds an ayah by voice, `ctrl+r` lists ayahs you slipped on.

## Limits

It compares letters only. It does not hear wrong vowels (harakat) or tajweed, and the speech model can mishear
you or silently "correct" a mistake. It does not replace reciting to a teacher.

## Remove

    rm -r ~/.local/share/sabr ~/.local/bin/sabr     (this also deletes your progress)

## Credits

- Quran text: Tanzil Project (tanzil.net), CC BY 3.0, verbatim copies only. Copied from github.com/risan/quran-json.
- Speech model: tarteel-ai/whisper-base-ar-quran, Apache 2.0, converted by hkhan0327. Sabr is not affiliated with Tarteel.
- Font: Amiri Quran, SIL Open Font License (OFL.txt).
