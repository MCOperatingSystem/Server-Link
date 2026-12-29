# Server Link

Connect the computers, servers and phones at home. One person makes the network (its
**creator**, the first admin); the others join it with its **network code**. The creator
can make any other machine an admin too (and take it back); only the creator chooses
admins.

A few clicks for everything, no wiring:

- **Messenger**: everyone in the network can message everyone and send files. Always on.
- **NAS** (one click on a computer): it keeps the shared folder. Every NAS computer has a
  full copy, so the files survive one of them breaking (RAID-1 style: newest copy wins, a
  computer that was off catches up, deleted files wait 30 days in `.server-link-deleted`).
- **Calls**: call any computer or phone of the network from any other (the 📞 button, or `server-link call NAME`).
  The sound goes straight between the two, encrypted like everything else. A phone rings loudly also in Do Not
  Disturb and on silent; Settings has a switch against being called.
- **My devices**: put your own computers and phones in a group (`server-link own add NAME`). Both devices show the
  same number and both have to say yes, and every other device of the group asks too. They then open each other's
  files (deleted ones go to the trash), and nobody else can, not even the network's admin.
- **The phone's own calls on the computer**: when somebody calls your phone, your computers show who it is, and one
  click picks up or declines. Android lets no app hear a phone call, so the voice goes over Bluetooth: pair the phone
  once with one of your Linux computers (PipeWire 1.4 or newer), and that one passes it on to your others. Without it
  the computers can only show and decline the call. How it works: `src/server_link/node/phoneline.py`, `line.py`.
  **Not tested yet with a real phone over Bluetooth.**
- **Connected AI** (one click on a computer, or an admin's click for a server): the other
  computers' MCOS AI uses that computer's AI by itself, with no pairing. Each
  computer's Server Link answers on `127.0.0.1:11436` like an Ollama and passes the calls,
  encrypted, to the AI computer (only the calls the assistant needs), and writes
  `~/.config/server-link/local-ai.json`, which the assistant reads. On the AI computer the
  service keeps the assistant's AI runner going (`mcos-local-ai --start-runner`) or uses an
  Ollama already there. A private chat never leaves the computer it's typed on.
  Several computers can be switched on: each also has an address of its own, listed in
  `~/.config/server-link/ai-computers.json`, so MCOS AI can spread a team of AIs over them.
- **Encrypted end to end**: every network has its own key (on the admins' machines). It
  signs a certificate for each machine that joins with the code; machines only talk to
  each other over TLS 1.3 with those certificates, always with **AES-256** (GCM; a connection
  that ends up with anything else is closed, on computers and phones), and an admin signs every change to the
  network (a machine checks that the creator made that admin). The code itself never crosses the network.
- Video goes at up to **4K**, on the graphics card's encoder where there is one.
- **Chip in with compute**: every computer is asked once whether the network (renders, compiling, AI agents) may use a
  part of it, from 2 cores up to half of them. MCOS AI then makes virtual machines there (Debian, Fedora
  or CachyOS, all with KDE), works in them with commands, mouse and keyboard, and copies files in and out. Every machine is
  in the list on the Network tab: open it to watch live, click or type in it to take over. At most half
  the memory is used, and machines nobody uses for an hour are switched off. Linux computers with
  virtualization (KVM) only. How it works: `src/server_link/node/compute.py`.
- **Heavy work**: drop a .blend or a folder with code in the *Heavy work* tab and every computer that chips in
  works on it at once (`server-link render`, `server-link build`). Animations are split by frame, one Cycles
  picture into strips (noise removal and compositing happen after they're put together, so there are no
  seams), C and C++ with distcc, a mod for many versions of Minecraft by version. Eevee pictures and other
  languages go to one computer, several builds next to each other. Files are rendered with the Blender version they were saved with. Physics nobody baked is worked out once, for all computers. A
  computer that goes away gives its part to the others. The result is in *Server Link/Finished*.
- **Builds of every kind, for every system**: Minecraft mods, Android apps, C, C++, Rust, Go, Zig, .NET, Java, Node.js,
  Electron, Tauri, Flutter, Godot, Python, Debian, Fedora and Arch packages, Arduino and other microcontrollers. The
  right compilers, SDKs and Java versions are downloaded in the virtual machine (`src/server_link/work/tools.py`), and what
  a project can be built for (Linux, Windows, ARM, Android, the web, …) is picked from a list (`server-link build FOLDER
  for=windows`). Unity and Unreal projects need their own editors. MCOS AI's coders use the same (`build_project`).
- **Apps for Mac and iPhone** are only built when they're picked, on a Mac with Apple silicon and macOS 26 or newer that
  chips in: in a macOS virtual machine ([tart](https://tart.run), shut off from the home network with softnet). iPhone apps come
  out unsigned: an iPhone only takes them signed with somebody's Apple account. **Nobody has tested this on a real Mac.**
- **Servers and compute**: everything chipped in runs in virtual machines, except on computers with the server
  package. Their admin sets how much everyone gets (up to 100%), an admin's own work always gets 100%, and
  renders run on the server itself, shut in a sandbox (bubblewrap: no network, none of its files), so they
  can use its graphics card. A virtual machine can't: on ordinary computers renders use the processor.
- **Virtual machines** from any ISO, on computers and servers alike. Each VM is its own
  machine in the network, with its own channels and its own inside setup, where its
  screen, sound, microphone and mouse & keyboard are nodes. "Open its window" is like
  sitting at it.
- **Mouse & keyboard** channels control a VM or a real computer from another one: a
  *Control window* shows a picture that arrives and sends what you do in it. On the
  computer being controlled it only works where its person wired *Mouse & keyboard here*,
  and on Wayland the desktop also asks them once.

- **Tabs**: **Network** (opens first: what this computer is, one click each, and the machines
  in the network), **Messenger**, **NAS**, **My devices** and **Settings**.
- **USB cable and Wi-Fi at the same time**: files (Messenger, the NAS, agents' machines) go over every
  connection two machines have at once, and the speeds add up. Pull the cable out or plug it in in the
  middle of a file and it carries on. It also goes through a machine in the middle: PC, cable, laptop,
  cable, phone, while the phone and the laptop take parts over their Wi-Fi. (The laptop can't read what
  it passes on.) How it works: `src/server_link/node/bond.py` and `ways.py`. Which cable:
  - *Two computers*: a **USB4 or Thunderbolt** cable when both have such a port, or a **USB link cable**
    ("USB 3.0 data transfer / bridge cable", with a small box in the middle; on Linux one with a Prolific
    PL-27A1 or PL-25A1 chip) for ordinary USB ports. An ordinary USB cable can't connect two computers.
    Both set themselves up where NetworkManager runs.
  - *Computer and phone*: the phone's normal USB data cable, with **USB tethering** on (Server Link on the
    phone offers it when it's on a cable). Leave Wi-Fi on. The computer may then use the phone for
    the internet too, which is the phone's Wi-Fi while that's on, and its mobile data otherwise.
- **Several networks**: a computer or phone can be in more than one network ("Join or make
  another network" in the ☰ menu; a picker at the top switches). Each network has its own
  service, identity, channels and inside setup. In Settings, sliders share the computer
  between its networks (compute, network speed, NAS space): a network gets its share when
  all are busy, and whatever the others leave unused.
- **NAS**: one shared folder that's the same on every computer that takes part (a Mirror
  folder box over a "NAS" channel between every two computers, made by the admin's service).
  Each computer's person turns it on in the NAS tab; it's off until they do, and can set the
  most space it may use there (when full, new files stay with the others).
- **MCOS Messenger** (in the app, or `server-link --messenger`): chats like a phone
  messenger over the text and file channels. Contacts are the machines' names; rename
  them for yourself only.
- **Joining**: with the code, through *any* machine of the network that's on, even when
  every admin's computer is off (a computer admin keeps a few sealed "free places" in the
  network; the code opens one, and the admin's computer names it when it's back). Without
  the code: *No code? Ask the admin to let you in*; every admin that's on gets an *Allow /
  Say no* question, and both screens show the same 6-digit check to compare. From the command
  line: `server-link ask`, `server-link asks`, `server-link allow NAME`, `server-link deny NAME`.
  Versions before 0.0.14 show the free places as machines named "Free place".
- **Remote desktop to servers** on the home network: the admin's *Remote desktop* button.
- **Servers can show up as several machines** (*Another machine on this computer*, in the More machines tab), each with its
  own channels and setup, without a VM.

download at: https://github.com/MCOperatingSystem/Server-Link/releases (or the MCOS Store)

## Windows, Mac and Android

- **Windows**: `server-link-VERSION-windows-setup.exe` from the release (`-windows-arm64-setup.exe` for ARM computers). (Windows may say it
  "protected your PC" because the installer isn't signed: click **More info**, then **Run anyway**.) It starts Server Link's
  service when you sign in, lets it through the firewall for machines on the same network, and brings
  ffmpeg along. Virtual machines need QEMU for Windows installed; the virtual camera and
  app sound aren't on Windows.
- **Mac (not tested)**: `server-link-VERSION-mac-apple-silicon-untested.dmg` from the release, or `mac-intel` for an
  Intel Mac. Nobody has tried it on a real Mac, so parts of it may not work. macOS 14 or newer. The first time, macOS
  says it can't check the app: close that message, open System Settings, Privacy & Security, scroll down and click
  **Open Anyway**. macOS keeps Server Link's service going from the first time you open it, and asks you before it uses
  the local network, the screen, the microphone or the camera. Virtual machines need QEMU installed. The virtual camera,
  the virtual microphone and app sound aren't on a Mac. A Mac becomes a server (the admin decides its setup) when the
  file `/Library/Application Support/Server Link/server` exists.
- **Android**: `server-link-VERSION.apk` from the release (the phone asks once to allow installing
  apps from the browser or file manager). Join with the network code; the
  phone gets text and file channels, MCOS Messenger and notifications, and live video and
  sound: tap a live channel to watch or listen, or to send the phone's camera or microphone
  (only while that screen is open; hold the phone sideways for the camera). Make sure the
  phone is on the same Wi-Fi as the others.
  A phone can also be the admin: **Make a new network on this phone**, or the network's
  creator makes a phone an admin too. **Manage the network** shows the code, the machines
  (rename, admin, AI contact, take out) and the channels (new, change, remove). Machines can
  join through a phone admin only while its Server Link app is open.
  The MCOS AI's phone app uses the network's connected AI through Server Link: the phone
  asks once whether it may (`AiProvider.kt`).
  **My devices** lists what the phone may allow: its files for your other devices, its phone calls on your
  computers, ringing in Do Not Disturb and calls on the lock screen. On Android 15 and newer, "total silence" (where even
  alarms are off) can't be lifted by an app: use the priority setting there.

## Packages

| Package | Install it on | |
| --- | --- | --- |
| **server-link** | every machine | the app and its background service |
| **server-link-server** | servers, next to server-link | marks the machine as a server: the admin decides its setup, not whoever is at its screen |

Each comes as .rpm (MC OS, Fedora), .deb (Debian, Ubuntu) and an Arch package. Needs
ffmpeg and QEMU (installed with it). Optional: `pactl` / PipeWire (microphones, speakers, app sound), python-dbus-next and
GStreamer's PipeWire plugin (screen sharing and being controlled on Wayland), xdotool
(being controlled on X11), v4l2loopback (virtual camera), libnotify, wl-clipboard or xclip. QEMU (virtual machines)
and espeak-ng (text to speech) come with the package; speech to text sets itself up the
first time it's used (or uses whisper.cpp when it's installed).

## The nodes inside a machine

The node editors are gone from the app (Dec 2026); the nodes still run what Messenger,
the NAS and older networks' channels need.


AI & text: **AI** (a Local AI model: questions and files in, answers out, with your own
instructions), speech to text, text to speech, notification, clipboard, text log, text
filter / template, keyword trigger, run command (a command that came in the admin's
suggestion only runs once the person here allows it). Files: watch folder, snapshot, **mirror folder (RAID backup)**: wire it to a two-way files channel on two or more machines and that folder stays the same on all of them (newest copy wins, a machine that was off catches up, a file deleted on one goes to the others' `.server-link-deleted` folder for 30 days).
Detect: motion detector, voice detector (both give on/off). AI is a node *inside* a
machine; between machines it's just text and files.

Inputs: microphone, app audio, audio file, test tone, camera, screen, video file, picture.
Outputs: speakers or Server Link's virtual microphone, virtual camera, preview window,
recorder, save sound, control window, mouse & keyboard here. In a VM: its screen, its
sound, its microphone, its mouse & keyboard. Sound: volume, auto loudness, compressor, limiter, ducking, noise
suppression, click removal, noise gate, filter, equalizer, pitch shift, stereo/pan, echo,
reverb, chorus, distortion, bitcrusher, robot voice, mix, delay, switch, splitter. Video:
crop, resize, picture-in-picture, multi-view, green screen, picture overlay, blur, flip &
rotate, colour grading, colour mixer, clock, live subtitles, video delay. Also: chat,
folder, on/off, on/off timer, note.

## For apps and scripts

The background service lets this machine's own programs plug into channels on
`127.0.0.1:47850`: send one JSON line `{"token": …, "channel": ID, "dir": "send"|"receive"}`
(the token is in `~/.local/state/server-link/local-token`), get `{"ok": true}` back, then
the connection is the channel. Text is one `{"text": …}` per line; files are a
`{"file": NAME, "size": BYTES}` line and then the bytes. It only flows when the channel's
end is wired to something in this machine's setup. An AI on one machine can talk to an AI
on another this way, over a text channel.

A mouse & keyboard channel carries JSON lines: `{"t": "move", "x": 0..1, "y": 0..1, "b":
buttons}` (1 left, 2 middle, 4 right, 8/16 wheel) and `{"t": "key", "k": X11 keysym, "d": 1|0}`.

`server-link --help` lists the commands (create, join, channel, suggest, setup, lock,
accept, send…), handy for servers without a screen.

## Building

`packaging/mcos-build.sh` (used by the MCOS Store's Build from source) or
`.github/workflows/build.yml`. Tests: `python3 -m unittest discover -s tests` (three
machines on one computer, with real ffmpeg video and sound between them).

Licence: GNU GPL v3 or later, see LICENSE.

## Compatibility

Every version from 0.0.9 on works with every other one, on Linux, Windows and Android.
`tests/test_compat.py` runs earlier releases (from their git tags, computers and phones)
next to the current one in CI. The rules: never rename or remove a field of the plan,
`/net/state` or a channel's header; older versions ignore fields they don't know; and a
new feature either behaves like older versions when its field is missing, or the new
admin writes the field into the plan once so every version reads it the same way.
