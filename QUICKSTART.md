# Dictate: quick start

Hold a key, speak, let go: clean, punctuated text appears where your cursor is, in any app.

Dictate needs somewhere to turn your speech into text. When you first open it, it asks which you want:

- **A PC that shares Dictate with me.** Someone (maybe you) runs Dictate on a PC with a graphics card
  and gave you a **link** (`https://name.something.ts.net/?t=…`) and a Tailscale invite. Free. Your
  voice only goes to that PC.
- **This computer's graphics card** (Windows with an NVIDIA card only; Dictate only offers it if you
  have one). Free and private: nothing leaves your computer. It downloads about 6 GB once.
- **This computer's processor** (any Windows PC, for example a ThinkPad or a laptop without a gaming
  graphics card). Free and private: nothing leaves your computer. It downloads about 2 GB once.
  Your text takes a second or two longer to appear than with the other choices.
- **An online AI service**: OpenAI, Anthropic (Claude), Google (Gemini) or xAI (Grok). You need an
  **API key** from that service (an account with a payment method or credit; usually a few cents per
  hour of dictation). Your recordings are sent to that service.

## 1. Install Dictate

### Windows

1. Download **Dictate-Windows-Setup.exe** and open it.
2. If Windows shows "Windows protected your PC", click **More info**, then **Run anyway**. (Dictate
   isn't from the Microsoft Store, so Windows doesn't recognize it yet.)
3. Click **Install**, then **Finish**. Dictate opens and asks how it should work (step 2).

### Mac (macOS 13 Ventura or newer)

1. Pick the right download. Open the Apple menu  › **About This Mac**:
   - "Chip: Apple M1/M2/M3/M4…": **Dictate-Mac-AppleSilicon.dmg**
   - "Processor: Intel…": **Dictate-Mac-Intel.dmg**
2. Open the downloaded file and drag **Dictate** onto the **Applications** folder.
3. Open **Applications** and double-click **Dictate**. The first time, macOS says it can't check
   the app. Click **Done**, then open **System Settings › Privacy & Security**, scroll down to
   "Dictate was blocked…", click **Open Anyway** and confirm with your password. (On older macOS,
   right-click Dictate in Applications, choose **Open**, then **Open** again.) You only do this once.
4. Dictate asks how it should work (step 2). Afterwards it asks for three permissions: allow the
   **microphone**, then click **Open System Settings** and turn on **Dictate** under
   **Accessibility** and under **Input Monitoring**. If macOS offers to **Quit & Reopen** Dictate,
   click it.

## 2. Set it up

Dictate asks **"Where should your speech be turned into text?"** Pick one and click **Continue**.

### A PC that shares Dictate with me

1. Install Tailscale from https://tailscale.com/download, sign in, accept the invite you were sent,
   and leave it connected. Dictate only works while Tailscale is on.
2. Copy your link, then paste it when Dictate asks and click **Connect**.

### An online AI service

1. Pick the service. If you don't have an API key yet, click **Open the website**, sign in, create an
   API key there and copy it:
   - OpenAI: platform.openai.com › API keys
   - Anthropic (Claude): platform.claude.com › API keys
   - Google (Gemini): aistudio.google.com › Get API key
   - xAI (Grok): console.x.ai › API keys
2. Paste the key and click **Check key**. Dictate checks it with the service and picks the right
   models for you.
3. **If you chose Claude:** Claude works with text, not audio, so Dictate asks for a second service
   (OpenAI, Gemini or Grok) to turn your speech into text, and a key for it. Claude then tidies the
   text up.

Your key is kept in your computer's password store (Windows Credential Manager or the macOS
Keychain), not in a file, and only ever sent to that service.

### This computer's graphics card

Click **Download**. A window shows the progress (10 to 30 minutes, depending on your connection).
Keep the computer on and connected until it says it's done. If it stops (no internet, for example),
open Dictate again and choose the same thing: it picks up where it stopped.

**Then:** Dictate says it's ready. Hold **Right Ctrl** (Windows) or **Right Option ⌥** (Mac),
speak, and let go.

### This computer's processor

Click **Download**. A window shows the progress (5 to 15 minutes, depending on your connection). As
above, if it stops, open Dictate again and choose the same thing: it picks up where it stopped.

**Then:** Dictate says it's ready. Hold **Right Ctrl**, speak, and let go. Your text appears a moment
after you let go; with **Type as I speak** on (in the menu), it appears word by word while you keep
talking, so you hardly wait at all.

## 3. The phone (only with a PC that shares Dictate)

1. Open the link in **Safari** (iPhone) or **Chrome** (Android). Allow the microphone.
2. Add it to your Home Screen: on iPhone, Share › **Add to Home Screen**; on Android, ⋮ › **Add to Home screen**.
3. Open **Dictate**. Hold the button and speak, or tap to start and tap to stop. Your words go in
   wherever the cursor is in the text box, and you can edit it freely. Everything in the box is
   copied after each dictation, so you can paste it anywhere.

## 4. Using it on a computer

| Do this | To |
|---|---|
| Hold the hotkey, speak, let go | type the cleaned-up text where your cursor is |
| Double-tap the hotkey … tap it again | talk hands-free |
| Esc while talking | cancel (hands-free, Dictate first asks whether to throw the dictation away) |
| Hold Shift while letting go | skip the AI cleanup once |
| Say "new line" / "new paragraph" | line break / blank line |
| Say "comma", "period", "question mark", "open quote" … "close quote" | that punctuation |
| Say "scratch that" | delete the last sentence |

Click where you want the text before you start talking: it goes wherever the cursor is.

## 5. The Dictate menu: turning it off and on, and other settings

Everything is in Dictate's **microphone icon**:

- **Windows:** in the taskbar, bottom right, next to the clock. If you don't see it, click the **^**
  arrow. **Right-click** the icon to open the menu. (To keep it in view, drag it from the ^ panel
  onto the taskbar.)
- **Mac:** in the menu bar, at the top right of the screen. **Click** the icon to open the menu.

| Menu item | What it does |
|---|---|
| (first lines) | what Dictate is doing right now ("Ready: hold Right Ctrl and speak"), and what it uses ("Using: Online: OpenAI") |
| **Turn off Dictate** / **Turn on Dictate** | Off: the hotkey does nothing and Dictate lets go of the microphone and of the connection. Use it when you want your computer's own dictation, a game or another app that uses the same key, or just a break. The icon goes dim. Choose **Turn on Dictate** to bring it back. |
| **Notes…** | opens your notes (see below) |
| **Language** | English, Español, Français |
| **Hotkey** | the key you hold. Windows: Right Ctrl or Right Alt (useful if your keyboard has no Right Ctrl). Mac: Right Option, Right Command or Fn (for Fn, also set System Settings › Keyboard › "Press 🌐 key to" to **Do Nothing**). |
| **Microphone** | which microphone to use. "Same as the system" follows your computer's sound settings. **Computer audio (what's playing)** transcribes what's coming out of your speakers instead, like a video or a call (see below). |
| **Type as I speak** | ticked: your words appear as you talk, and are tidied up as you go; unticked: everything at once when you let go of the key |
| **Sounds** | the small beeps when it starts and stops listening |
| **Start when I log in** | ticked: Dictate starts by itself when you log in (it's on after setup) |
| **Change how Dictate works…** | pick a different option from step 2, paste a new link, or enter a new API key. Dictate restarts with the new setup. |
| **Check for updates…** | looks for a newer version of Dictate and installs it (see step 7) |
| **Advanced settings…** | the settings file, for rare tweaks. You shouldn't need it. |
| **Quit Dictate** | closes Dictate completely until you open it again (Start menu on Windows, Applications on Mac) or until you next log in |

**Using your computer's own dictation instead:** choose **Turn off Dictate** (or **Quit Dictate**),
then use the built-in one: on Windows press **Win + H**; on a Mac use **Edit › Start Dictation**
(or the 🎤 key). Turn Dictate back on from the same menu when you're done.

**Video calls (Zoom, Teams, Meet):** you can leave Dictate on. It only listens while you hold the
hotkey, and other apps can use the microphone at the same time.

**The icon's colors:** white = ready, red = listening, amber = working, dim = turned off, grey with
a red line = can't reach the PC or the online service (open the menu: the first line says why).

### Is it listening?

While Dictate listens, a small dark badge appears at the top of your screen: a red microphone and a
waveform that moves as you speak (and a red dot next to the title in the Notes window). After you let
go it turns amber and says **Transcribing…** until your text arrives, then disappears. You can keep typing and clicking: the badge never gets in the way.

### Typing as you speak

With **Type as I speak** ticked, your words appear about a second after you say them. Every so often
the AI tidies up the last few sentences on screen (punctuation, filler words, numbers), and once more
when you stop. A few things to know:

- The words go into the window you started in. If you switch to another window (to press play on a
  video, say), Dictate waits, and the badge says so; it catches up when you come back. When you
  stop, it goes back to that window to finish.
- If you click or type in that window while it's typing, what's already there stays as it is, and
  the next words go where your cursor is now. Dictate only ever changes text it typed itself.
- Apps that change what you type (Word's AutoCorrect, code completion in an editor) can get in the
  way. Turn **Type as I speak** off for those: the text then arrives all at once.

### Stopping a hands-free dictation

Pressing Esc in the middle of a hands-free dictation doesn't throw it away right away: Dictate asks
first. **Throw it away** (it also removes the words typed so far), **Stop and keep it** (as if you'd
tapped the hotkey), or **Keep dictating**. It keeps listening while it asks, so nothing is missed.
Turning Dictate off, quitting, updating or changing the hotkey in the middle of one asks the same.

### Transcribing a video or a call

Choose **Microphone › Computer audio (what's playing)** in the menu. Now the hotkey listens to your
computer instead of to you: click where the text should go (a note, a document), then hold the hotkey
while the video or call plays, or double-tap it to go hands-free and tap once more to stop. The text
appears when you stop (or as it plays, with **Type as I speak**). On a call it hears the other
people, not you. Words like "comma" or "new
paragraph" in the video stay words. Choose your microphone again under **Microphone** to go back to
dictating.

- **Mac:** the first time, macOS asks to let Dictate record your screen and system audio. Dictate
  only uses the sound. Allow it in System Settings › Privacy & Security › **Screen & System Audio
  Recording**, then quit and reopen Dictate.

## 6. Notes

Choose **Notes…** in the menu to open a notes window: folders on the left, your notes in the middle,
the open note on the right. Notes save as you type, so there's no Save button. Dictation works in
it like anywhere else: click into a note, hold the hotkey and speak.

- **New note:** **+ New note** (or Ctrl+N; ⌘N on a Mac). It goes into the folder you're looking at.
- **Folders:** **+ New folder**. Right-click a folder (Control-click on a Mac) to make a folder
  inside it, rename it or delete it. Drag a note onto a folder to move it there, or use the folder
  name above the note. Drag a folder onto another folder to put it inside.
- **Search:** type in the search box. It finds every word you type, in the title and the text
  (upper/lower case and accents don't matter: "cafe" finds "Café"). The boxes under it narrow the
  search to **Title only** or **Text only**, and to a period: pick one (Today, Last 7 days…) or type
  a date (2026-11-20, 2026-11, 2026, or 2026-11-01 to 2026-11-15). The last box picks which date
  that means: when the note was **Edited** or **Created**. Click **Title** or the date above the
  list to sort by it.
- **Deleted by mistake?** Deleted notes wait in **Recently deleted** for 30 days. Open it, pick
  the note and choose **Restore**.

### Ask AI about your notes

Click **✦ Ask AI** under the folders (or press Ctrl+J; ⌘J on a Mac). A panel opens on the right:
pick the AI at the top, what it's about (**This note**, **This folder** or **All notes**), then a
shortcut (**Summary**, **Study guide**, **Quiz**, **Flashcards**, **To-dos**) or type a question in the
box at the bottom and press Enter (Shift+Enter for a new line, Esc to stop an answer). You can ask
follow-up questions. Under an answer: **Save as note** (a new note in the
same folder), **Add to note** (at the end of the open note) or **Copy**.

Connecting, the first time:

- **ChatGPT** uses your own ChatGPT plan (Go, Plus, Pro or Business). Click **Continue with ChatGPT**,
  sign in on ChatGPT's page in your browser and allow Dictate. No API key. You can see and limit
  what Dictate uses at chatgpt.com › Settings › Usage.
- **Claude** uses your own Claude plan (Pro or Max) through Claude Code, Anthropic's free command-line
  app (Anthropic doesn't let other apps sign in to Claude themselves). Install it once: the panel
  shows the command to paste in a terminal. Then click **Sign in to Claude**: it opens Claude's page
  in your browser.
- **Gemini** and **Grok** need an API key (paid per use; Google and xAI don't let other apps use
  their plans). If you set one up for online dictation, it's already there.
- **Open in browser instead** works with all four, with no connecting: it copies your question and the
  notes, and opens that AI's own website, where you paste them.

Your notes only go to the AI you picked, and only when you ask. The AI can only answer: it can't
open files or do anything on your computer.

Your notes stay on this computer, in one file: `%LOCALAPPDATA%\dictate\notes\notes.db` on
Windows, `~/Library/Application Support/dictate/notes/notes.db` on a Mac. No account, and nothing
goes online unless you use Ask AI. To back them up, copy that file (with Notes closed). Uninstalling Dictate keeps it.

## 7. Updating and uninstalling

- **Update (Windows):** choose **Check for updates…** in Dictate's menu, then **Update now**. Dictate
  downloads the new version, closes, updates itself and starts again (about a minute). Or download
  the new **Dictate-Windows-Setup.exe** yourself and run it. Your setup, settings and notes are kept.
  (With your own graphics card, Dictate updates its engine the next time it starts, in about a minute:
  the 6 GB download isn't repeated.)
- **Update (Mac):** choose **Check for updates…** in Dictate's menu, then **Download**: the new
  version goes to your Downloads folder. Quit Dictate from its menu, open the download, drag Dictate
  into Applications and choose **Replace**. macOS then forgets the permissions: in **System Settings › Privacy & Security**, under
  **Accessibility** and **Input Monitoring**, select Dictate, remove it with **–**, then open Dictate
  and allow it again.
- **Uninstall (Windows):** **Settings › Apps › Installed apps › Dictate › Uninstall**. This also
  deletes the 6 GB download of the graphics-card option. API keys stay in Credential Manager
  (search for "Credential Manager" in the Start menu › Windows Credentials › the entries with
  "Dictate" in their name)
  until you remove them.
- **Uninstall (Mac):** open Dictate's menu, untick **Start when I log in**, choose **Quit Dictate**,
  then drag **Dictate** from Applications to the Trash. API keys stay in the **Keychain Access** app
  (search for "Dictate") until you delete them.
- **Stop using an API key:** delete it on the service's website. Dictate can't use it any more.

## If it doesn't work

- **The icon is grey with a red line:** with a PC's link, Tailscale is off on this computer, or the
  other computer is off or asleep; Dictate reconnects by itself when both are back. Online, check
  your internet connection.
- **The menu says "Didn't work: … rejected the API key" or "out of credit":** check your account on
  the service's website (payment method, credit, limits), or choose **Change how Dictate works…**
  and enter a new key.
- **"The link is out of date" / "wrong token":** ask for a new link, then choose **Change how
  Dictate works…** and paste it.
- **Nothing happens when you hold the key:** check the icon isn't dim (choose **Turn on Dictate**).
  On a Mac, check that Dictate is turned on under **Accessibility** and **Input Monitoring** in
  System Settings › Privacy & Security.
- **The text appears in the wrong place:** click where you want it before you start talking.
- **No Right Ctrl key (many newer laptops):** pick **Right Alt** under **Hotkey** in the menu.
- **Mac: "Dictate is already running" or the app won't open from the download:** drag it into
  Applications first, and open it from there.
- **The graphics-card setup didn't finish:** open Dictate again and choose the same option; it
  continues where it stopped. If it keeps failing, choose a different option, and send the file
  `local-setup.log` from `%LOCALAPPDATA%\dictate\logs` to whoever shared Dictate with you.
