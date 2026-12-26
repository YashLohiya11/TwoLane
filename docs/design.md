# TwoLane: design

How TwoLane works, why it works that way, and what is known about its limits. As of version 1.1.1, December 2026.

## Why
In a hostel room, WiFi gives about 15 Mbps and a 5G phone over USB gives about 15 Mbps. Windows uses
only one of them at a time. TwoLane downloads over both, so files and games arrive in about half the time.
Copying that situation (15 + 15 Mbps) with a real file gave 29.3 Mbps instead of 14.8.

It is for students and anyone else with two similar, slowish connections. It is free.

## What the user sees
One Windows window with two pages. Both show WiFi speed + phone speed = total speed.

- **One file:** paste a link, press Download.
- **Games and apps:** turn it on, open Steam or Epic from there, and download as usual. No link needed.

## One file: what it does
- Uses every connection that is on. A connection can join or drop out during a download.
- Rests the phone when it adds under 10% to the speed, because that costs mobile data for almost nothing.
  Slow WiFi keeps helping, because it is free and can never hold the download up.
- Stops using the phone at a mobile-data limit the user sets. WiFi carries on.
- Resumes unfinished downloads, also after closing the app, and also from a fresh link to the same file.
- Checks that every byte arrived before giving the file its real name.

## Games and apps: how it works (added 2026-12-26)
One connection of a program can only go one way, so its speed can't be split. But game stores fetch a game over several
connections. A relay inside the computer (`relay.py`, 127.0.0.1:2626) takes those and sends each one over WiFi or the
phone. It never looks into encrypted connections.

**How programs find the relay**
- Many programs ask Windows. While this is on, the "setup script" setting of Windows names the relay for the websites of
  game stores, and nothing else. Steam reads it when it starts.
- Epic's launcher doesn't ask Windows, only its own environment. So TwoLane opens it with that.
- With "Speed up all other programs too", the script names the relay for every website. That is off by default: programs
  from the Microsoft Store may not talk to a program in the computer, and wait 21 seconds before they go directly.

**Which way a connection goes**
- Steam: over the connection that is least busy. If both are, the one Windows prefers.
- Epic: the way Windows prefers, because it uses one connection for a whole game. See below.
- Other programs: the way Windows would choose, until they have three connections to one website. That is a download.
- Browsers: always the way Windows would choose. Logins, banks and video sites don't like changing addresses.
- If a website doesn't answer over one connection, the other one takes over without the program noticing. The first one
  gets another chance after 15 seconds, then after longer and longer pauses.
- A connection that leads nowhere or to a login page isn't used until it works. At the mobile-data limit, the phone
  stops.

- Over the connection Windows prefers, Windows also chooses the kind of address (IPv4 or IPv6). The phone has both.

**Epic's games** (`epic.py`, a tick box, off by default)

The real launcher (0.139) fetches a whole game through one HTTP/2 connection, 24 pieces of 1 MB at a time. Nothing we
could set makes it use more. But whenever it is about to fetch a piece, it first looks into `.egstore\chunk_cache` in the
game's folder. So TwoLane fetches pieces it will need soon over the connection it leaves free, and puts them there.

- *What to fetch:* Epic's list of pieces and files is in that folder too. How far Epic is shows in the size of the files.
  It does files over 100 MB first, then the others in the order of the list, and small ones in between. When it switches
  isn't visible, so each of these three kinds keeps its own distance.
- *The distance:* what Epic is working on, plus what it can fetch in twice the time a piece takes us. Too close, and a
  piece is fetched twice. Too far, and there is little left to do at the end.
- *Being sure:* it joins in after 20 MB have visibly arrived in the game. Every piece is checked before it goes into the
  folder. Epic counts in its log what it takes from there. If it doesn't take ours, TwoLane stops.
- *Not helped:* updates, locked or unknown lists, files that are only for some (they may not be wanted), and a disk that
  would have less than 2 GB left.
- *Cleaning up:* a piece goes 15 seconds after the last file that needs it is complete.

**Leaving things as they were**
- The Windows setting that was there is written down first and put back when this is turned off or TwoLane closes. After
  a crash that happens at the next start of TwoLane or of Windows. A proxy that was there already is never replaced.
- Stores remember the way until they close. So the relay keeps passing on their connections, out of sight if need be.

## What it does not do
Speed up streaming, online play, calls, torrents, or a browser's own downloads; download things that need a login; fetch
several files at once by link.

## Limits we accept
- A site must be able to send part of a file. If it can't, TwoLane uses the faster connection only.
- Windows only. No admin rights, no servers of ours, nothing collected. One Windows setting changes while "Games and
  apps" is on.
- If TwoLane is stopped by force while Epic is open, Epic is offline until it is opened again.
- The help for Epic builds on how its launcher works today. A new version may end it. Then Epic downloads as before.

## Checked for real, 2026-12-26
- A 35 MB file through the finished app, with each connection held at 15 Mbps: 9.7 s over both, 18.9 s over the phone
  alone (1.94 times as fast). Both files matched the published checksum.
- Both connections got the same file from Node.js, GitHub, Python, Google, Mozilla, Blender, Steam, OVH and kernel.org.
  Different mirrors of one file (VLC, Fedora) were recognised as the same file.
- TwoLane doesn't pose as a browser: SourceForge and VLC give browsers a web page instead of the file.
- First real use, a 74 GB file over one phone's hotspot and another phone on USB: 37.0 + 34.2 = 71.2 Mbps. The USB phone
  alone did about 320 Mbps from a faster website that day, so this website was probably limiting each connection. Then
  adding them helps even when both are fast.
- The relay with made-up stores on this computer, 15 + 15 Mbps: Steam's way of downloading (8 connections) went from
  15.0 to 29.9 Mbps. A browser stayed at 15.0. Its own top speed is about 5 Gbps.
- The real Epic with version 0.2.0 and a 44 GB game: **much slower than without TwoLane.** Epic's only connection was
  sent over WiFi (about 60 Mbps at best) because both were equally free. Over the phone it did 328 Mbps the same
  afternoon. Now it goes the way Windows prefers.
- Whether Epic uses pieces that others put into its folder: 26 real ones were put there. It opened each one it got to, at
  the moment it needed it, and didn't complain.
- The help for Epic with a made-up launcher and game, 160 + 160 Mbps: 786 MB in 25 seconds instead of 39, nothing
  fetched twice. The first seconds and the last pieces are Epic's alone, so larger games gain more.
- The help for Epic with the real launcher (0.3.0, the last 3.2 GB of the same game): WiFi 1.46 GB and phone 1.78 GB in
  about 92 seconds, so 281 Mbps on average and 350 at best. Epic's own connection did about 127 of that. None of the
  1737 pieces from TwoLane was late or damaged. Epic found no damaged file and removed the folder of pieces at the end.
  This doesn't show a gain over the phone alone, which had reached 328 Mbps earlier that day. Epic's own connection had
  ended up on WiFi, because the launcher opens about a dozen short ones first and 0.3.0 spread them. 1.0.0 keeps them all
  on the way that Windows prefers. That has only been tested with a made-up launcher so far.

- The real Steam with 0.3.0 and a large game, for about three minutes: Steam reported 317, 300 and 269 Mbps. The phone
  brought almost all of it, because the WiFi signal was weak (about 20 Mbps).
- Very different speeds: a phone that did 360 Mbps alone did 330 next to a 30 Mbps WiFi, so nothing was gained. Steam
  keeps about 11 connections open for the whole game, and the relay gives each side half of them. With 20 + 320 Mbps and
  made-up servers that allow 40 Mbps per connection, that made 210. With 15 + 15 and 50 + 100 nothing is lost.

Not tried yet: a whole game with Epic from the start, and a real hostel room.

## Known gaps
- WiFi that comes from a phone's hotspot costs mobile data too, but TwoLane counts it as free WiFi. Windows doesn't mark
  it as metered, so the user would have to say so, for example with a tick box.
- Networks where the internet only works through a proxy.
- Websites that tie a link to one internet address. Only the connection that matches can fetch the file.
- Windows looks up a website's address once for all connections. With two different providers, one of them may be sent
  to a distant server, or to one it can't reach.
- After a crash in the middle of a file that can't come in parts, a `.part` file stays behind.
- The phone doesn't rest for games and apps, however slow it is.
- The app isn't signed, because that costs money every year. So Windows warns when it is opened for the first time, and
  virus scanners may distrust a program that changes the proxy setting.

## Approaches considered
1. **Own small engine in Python (chosen).** Already proven on the real connections. No extra downloads, and it
   can do per-connection data limits.
2. aria2 with a window on top. Mature, but has no data limit per connection and is an extra program to ship.
3. A system-wide tool that catches everything, with a network adapter of its own. net-merge and HypoMux already do this
   for free, but it needs drivers and admin rights. For games and apps, a relay that programs find by themselves is
   enough.
4. A fixed proxy address in Windows instead of a script. Simpler, but if TwoLane crashed, every program would be
   offline. With the script they wait two seconds, once, and then go directly.
5. For Epic: opening its encrypted connection inside the relay and splitting the questions. It would need a certificate
   of ours that Windows trusts for everything. Too dangerous for a download tool.
