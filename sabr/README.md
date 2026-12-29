# sabr

Recite the Quran from memory in your terminal and see every mistake: wrong words, skipped words and wrong harakat.
Free, no account.

## Install

    ./install.sh
    sabr

Needs Linux, kitty (or Ghostty, not tested), Python 3 and a recorder (`parec` or `arecord`, usually already there).
Install `mpv` to listen to reciters. The installer downloads two speech models once (210 MB). Run it again to update;
your progress is kept.

## Windows

Double-click `Install-Sabr.bat` (or run `install.ps1`). It needs Python 3.12 from python.org, with "Add python.exe to PATH"
ticked. Then open a new terminal and type `sabr`. Sabr opens in its own window, not in the terminal, and the same keys work.
The installer adds `sabr` to your PATH and needs about 250 MB free for the models.
Windows is not tested on a real PC yet; the Linux version is.

## Reciting

Type a surah name, a number, `2:255` or `juz 30`, then press enter and recite.

- White: right
- Red, solid line: wrong, skipped, or wrong harakat. The bottom line shows what you said and what it should be.
- Amber, dotted line: unclear, so check it yourself
- Gold: where you are now

In the menu you can also turn on a buzz (the terminal bell, or a beep on Windows) for each mistake, and "Don't go on until fixed", which makes you say a wrong word right before the next phrase starts.

On the results screen, `w` recites just the wrong ayahs again, one at a time. In the menu, "Show mistakes" picks
"as you recite" or "at the end".

Letters are checked while you recite. Harakat are checked just after each pause, by a second, larger model. That model also catches a long vowel said short (or a short one drawn out), and each mistake then shows
what you said with its harakat. It does not count how long a madd is held.

| Key | Does | Key | Does |
|---|---|---|---|
| `s` or space | pause or go on | `l` | listen to a reciter from this ayah |
| `h` | hide or show the text | `m` | similar ayahs elsewhere |
| `p` | peek at a word | `b` | bookmark this ayah |
| left, right | next, previous ayah | `r`, `esc` | restart, finish |

## Menu (`tab`)

Find by voice, tests, revision, mistake history with your own recordings, goals, statistics and badges, bookmarks,
78 translations, and reciters with repeat.

## Privacy

Your voice never leaves this computer. Phrases with a mistake are saved in `~/.local/share/sabr/clips` so you can hear
them again (the newest 200); the menu can delete them. Translations and recitations are downloaded when you pick them.

## Limits

- It can mishear you. On 600 published test recordings, the live model's text led to wrongly flagged words about
  1 in 600 to 1 in 250 for trained reciters, and 4 in 100 for ordinary people on phones.
- The harakat model learned from professional reciters only, and its author says not to treat it as a verdict on a
  student. Treat red harakat as "check this", not as final.
- The last vowel before a pause is not checked, because stopping drops it. Tajweed is not checked.
- It does not replace reciting to a teacher.

## Remove

    rm -r ~/.local/share/sabr ~/.local/bin/sabr     (this also deletes your progress)

On Windows, delete the folder `%USERPROFILE%\.local\share\sabr` and `%USERPROFILE%\.local\bin\sabr.cmd` (this also deletes your progress).

## Credits

- Quran text: Tanzil Project (tanzil.net), CC BY 3.0, verbatim copies only. Copied from github.com/risan/quran-json.
- Live speech model: huggingface.co/Abdou/quran-asr-small, MIT.
- Harakat model: huggingface.co/mrmuminov/quran-fastconformer-ctc-ar, CC BY 4.0, derived from NVIDIA's
  stt_ar_fastconformer_hybrid_large_pcd_v1.0, CC BY 4.0.
- Translations: QuranEnc.com and public domain, via github.com/risan/quran-json. Recitations: everyayah.com.
- Font: Amiri Quran, SIL Open Font License (OFL.txt).
