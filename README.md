# Server Link

Connect the computers, servers and phones at home. One person makes the network (the
**admin**); the others join it with its **network code**.

- **Channels** go between machines: **text**, **files**, **live video**, **live audio** and
  **mouse & keyboard**,
  one way or both ways, as many as you like (several audio channels to one PC, for example).
  The admin makes them.
- **Inside each machine** there's a node setup (like Audio Nodes) that decides what the
  channels are plugged into: a chat, a folder, the camera, the screen, the microphone, the
  speakers, a virtual camera or microphone for other apps, a recorder, and sound and video
  effects. Nothing arrives or leaves that isn't wired there.
- **The person at the machine decides.** The admin can look inside every machine and
  *suggest* a setup. A server takes it by itself; a computer with auto-accept on takes it
  at once (and its person can change it after); otherwise the person looks at it and takes
  it or says no. **Locks** keep parts of a setup away from every suggestion, like
  "never change what sends live video" for the webcam.
- **Encrypted end to end**: every network has its own key (on the admin's machine). It
  signs a certificate for each machine that joins with the code; machines only talk to
  each other over TLS 1.3 with those certificates, and the admin signs every change to the
  network. The code itself never crosses the network.
- Video goes at up to **4K**, on the graphics card's encoder where there is one.
- **Virtual machines** from any ISO, on computers and servers alike. Each VM is its own
  machine in the network, with its own channels and its own inside setup, where its
  screen, sound, microphone and mouse & keyboard are nodes. "Open its window" is like
  sitting at it.
- **Mouse & keyboard** channels control a VM or a real computer from another one: a
  *Control window* shows a picture that arrives and sends what you do in it. On the
  computer being controlled it only works where its person wired *Mouse & keyboard here*,
  and on Wayland the desktop also asks them once.

download at: https://github.com/MCOperatingSystem/Server-Link/releases (or the MCOS Store)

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

AI & text: **AI** (a Local AI model: questions and files in, answers out, with your own
instructions), speech to text, text to speech, notification, clipboard, text log, text
filter / template, keyword trigger, run command (a command that came in the admin's
suggestion only runs once the person here allows it). Files: watch folder, snapshot.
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
