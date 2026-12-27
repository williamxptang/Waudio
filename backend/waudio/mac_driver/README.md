# mac-driver

Talk, and a language model on this Mac drives the pointer and the keyboard. How the parts fit: [`__init__.py`](__init__.py).

## Eyes and hands

| File | Does |
|---|---|
| [`eyes.py`](eyes.py) | asks the app for the front window (controls, numbered, and a picture), re-checks a control before it is used, shows the ring, hears the owner's own mouse; a line each way, matched by id, with a time limit |
| [`MacDriver.swift`](../../../packaging/macos/MacDriver.swift) | the app's end of those lines: reads Accessibility and the window's picture, draws the ring, watches the mouse (its header lists the lines) |
| [`hands.py`](hands.py) | the hands as the other parts import them; the work is in [`platforms/macos_hands.py`](../platforms/macos_hands.py): pointer, keyboard, typing and opening apps; every event tagged as ours; a stop leaves no button or key down |

- A look takes at most 250 ms and lists at most 120 controls; past either, `more` says so.
- A password field's value is never read. Of a web page's address only the host name leaves the app.
- The model sees a window's picture as a square of 1000 by 1000 (`qwen4.py`): it mixes up pixels and thousandths, and there they are the same. (In a second look, of 704, it answered in thousandths each time.)
- A click on a spot in the picture is made exact first, in two layers. The rules, the ring and the question are about the
  exact spot.
  1. The app looks around the spot (`eyes.near`): the control Accessibility knows there, and the words and shapes Apple's
     Vision sees. [`aim.py`](aim.py) takes the one thing called what the owner asked for, or the one shape there; about 0.02 s.
  2. Unsure, the model looks again (`mind.closer`): the part around it, enlarged, the same words, without thinking; about
     0.45 s. An answer without a spot leaves the first.
- Before you are asked about a spot, it is compared with the picture the model saw (`aim.unchanged`): changed there, the
  model looks again. A ring shows which spot is asked about (of a drag: from where to where).
- Return in a browser's address bar always asks, and so does clicking a suggestion under it or "Paste and go": an address
  can carry what is on the screen to whoever is named in it. Your Allow is for the address standing there then. Return
  stays free in a search box named just "Search" (or 搜索, 搜尋); any other asks.
- Words on buttons that need your Allow: English and Chinese in [`rules.py`](rules.py), fourteen more languages in
  [`words.py`](words.py).
- An action you stop half way is noted in the conversation as perhaps partly done, never as done.
- Vision gets ready when a session starts; its first time in a new build can take a minute. Until then, layer 2 does it.
- The app keeps the newest picture in memory for this, until the session ends.
- A picture is of the front window only, so an open menu (a window of its own) is in the list but not in the picture.
- A look asks Chrome and Electron apps to build their Accessibility tree (Show only too), and switches that off again when the session ends.
- Nothing asks macOS for a permission except Settings' own button (`ask_picture`).

## Trying it by hand

Reading real windows needs your permission, so no check does it. With the new build installed:

1. System Settings → Privacy & Security: Waudio is allowed to use other apps (it already is, for dictation).
2. Settings → mac-driver: turn on **Show only**. Nothing is clicked or typed; you only see rings.
3. Open Notes, switch mac-driver on and say "click new note". A green ring goes round the button.
4. Try a browser and a chat app: the ring sits on the control named, also on your second screen; "ask" is amber and dashed.
5. Move the mouse, click, scroll: what was waiting is dropped. The ring goes by itself after 6 s.
6. For pictures, press the mac-driver page's button for Screen Recording and allow it.
7. Then turn Show only off and try one harmless job ("open Notes and write hello").

Not yet seen on a real screen: how complete the list is per app, how long a look takes, whether macOS keeps our tag on
the events it hands back to the watcher (if not, mac-driver's own clicks would count as yours), and the picture.
