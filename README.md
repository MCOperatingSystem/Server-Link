# Server Link

Use a home server on the same network from your other computers. Two apps, one repository:

| Package | Install it on | What it does |
| --- | --- | --- |
| **server-link-server** (Server Link Server) | the home server | Shares this computer: its AI models (Local AI), its Minecraft servers (MC OS Server) and folders you pick (a network drive). |
| **server-link** (Server Link) | the computers you use | Finds the home servers on the network, pairs with them, and uses what they share. |

Any number of home servers can be on one network; each shows up by its own name.

## Using it

1. On the server: install **Server Link Server** from the MCOS Store, open it and tick
   **Share this computer with my other computers**.
2. On your computer: install **Server Link** and open it. The server shows up by itself.
   Press **Connect**.
3. On the server press **Pair a device**. Type the code it shows on your computer. Done.

Then, in Server Link:

- **AI models**: tick **Run Local AI on this server**. Local AI on your computer then runs its
  models on the server's graphics card (and picks models that fit the server).
- **Minecraft servers**: see the server's Minecraft servers, start or stop them, and
  **Copy address** to paste in Minecraft (Multiplayer → Add Server).
- **Shared folders**: **Open the shared folders** opens them in the file manager. They're also
  in its sidebar under the server's name. By default the server shares a folder named
  `Shared` in its home folder; add more in Server Link Server.

A server without a screen: `server-link-server on` switches sharing on, `server-link-server pair`
prints a pairing code, `server-link-server status` shows what it shares and with whom.

## Safety

- Only paired computers can use a server. Pairing needs the code shown on the server's
  own screen (10 letters and numbers, works once, for 10 minutes, 5 wrong tries).
- Everything goes over HTTPS with the server's own certificate. The code never crosses the
  network: both sides prove they know it with an HMAC over the certificate's fingerprint, so
  another device in the middle can't pair or pretend to be the server. After pairing, a
  computer only talks to the certificate it paired with.
- Shared folders: nothing outside them can be reached, also not through links.
- Remove a computer any time in Server Link Server (**Remove**), or **Forget this server** on
  the computer.

## How it works

- The server runs `server-link-server.service`, a systemd **user** service (so it shares the
  same Minecraft servers and AI models as its user), on TCP port 47820, and announces itself
  with mDNS (`_server-link._tcp`). "Keep sharing after a restart" turns on systemd lingering.
  The package lets port 47820-47839 and mDNS through firewalld or ufw when one is on.
- Each computer runs `server-link-agent.service` (user service, on at login). It forwards
  `127.0.0.1:11436` to the chosen server's AI (Local AI reads `~/.config/server-link/local-ai.json`)
  and `127.0.0.1:47830` and up to each server's shared folders (WebDAV), and follows the
  servers when their address changes.
- Minecraft servers are MC OS Server's own `mcos-server@ID` user services; the AI is Local AI's
  own Ollama (`127.0.0.1:11435` on the server), started by the service when needed.

API of the server (HTTPS, `Authorization: Bearer TOKEN` except the first two):
`GET /api/hello`, `POST /api/pair`, `GET /api/info`, `GET /api/minecraft`,
`POST /api/minecraft/ID/start|stop`, `POST /api/forget`, `/ai/…` (Ollama's API), `/files/…` (WebDAV).

## Building

Every merge to `main` releases both packages as `.rpm`, `.deb` and Arch packages
(`.github/workflows/build.yml`). Locally: `packaging/debian/build-deb.sh VERSION`, or
`MCOS_SYSTEM=pacman MCOS_VERSION=0.1.0 MCOS_OUT=out packaging/mcos-build.sh`.
Tests: `python3 -m unittest discover -s tests`.

Run from the source: `src/server-link`, `src/server-link-agent`, `src/server-link-server`
(needs PyQt6, python zeroconf, openssl).
