# TwoLane

[![Newest version](https://img.shields.io/github/v/release/YashLohiya11/TwoLane?label=version)](https://github.com/YashLohiya11/TwoLane/releases/latest)
[![Tests](https://github.com/YashLohiya11/TwoLane/actions/workflows/tests.yml/badge.svg)](https://github.com/YashLohiya11/TwoLane/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

**Combine WiFi and USB tethering on Windows for faster downloads.** Windows normally uses one connection at a time.
TwoLane downloads over your WiFi and your phone together, so the two speeds add up. It works for any file with a download
link, and for games on Steam and Epic.

![TwoLane while Epic downloads a game: 151 Mbps over WiFi plus 199 Mbps over the phone make 350 Mbps](docs/screenshot.png)

With both connections held at 15 Mbps, a 35 MB file took 10 seconds. Over one of them it took 19. It helps most when both
are about equally fast, like slow hostel WiFi and a phone with a weak signal.

It is free and runs on Windows 10 and 11 (64-bit). It needs no account and no admin rights, and
[collects nothing](#is-it-safe).

## Download

1. **Get [TwoLane-Setup.exe](https://github.com/YashLohiya11/TwoLane/releases/latest/download/TwoLane-Setup.exe)** and open it.
2. **Press Install.** After that, TwoLane is in your Start menu.

Windows may say "Windows protected your PC", because the app isn't signed. Signing costs money every year. If you got it
from this page, choose "More info", then "Run anyway". You can also [run it from the code](#running-it-from-the-code).

- **To update,** get the newest installer and open it. Your settings stay.
- **To remove it,** go to Settings, Apps, and choose TwoLane, then Uninstall. That deletes its settings too, but not
  what you downloaded.
- **Without installing:** get
  [TwoLane.zip](https://github.com/YashLohiya11/TwoLane/releases/latest/download/TwoLane.zip), right-click it, choose
  "Extract All", and open TwoLane.exe in the new folder. It keeps its settings in `%APPDATA%\TwoLane`.

## Is it safe?

You are about to run a program from someone you don't know, so here is what it does and how to check that.

**Your data stays with you.** TwoLane has no ads and no tracking, and I have no server that it could send anything to.

- It connects to the websites you download from. Games and apps also asks a test page of Microsoft and one of Google
  whether each connection works. Those two are the only websites written into the code.
- When Steam, Epic or another program downloads through it, encrypted traffic (https) stays encrypted. TwoLane sees the
  name of the website, but no passwords and nothing else inside. It doesn't install a certificate. Traffic without
  encryption (http) is passed on without being saved.
- It saves its settings and a [list for troubleshooting](#good-to-know) on your computer, in `%APPDATA%\TwoLane`.
- For Epic, it reads the launcher's download list and log files on your computer, to see which parts of a game come next.
- It changes [one Windows setting](#good-to-know), only while Games and apps is on, and puts it back afterwards.
- Other computers can't connect to it, and it doesn't start with Windows.

**You can check all of this.**

- All the code is on this page, and it uses nothing but Python itself. The connections are made in
  [relay.py](twolane/relay.py) and [web.py](twolane/web.py).
- I don't upload the installer from my own computer. GitHub builds it from this code, and
  [everyone can see how that went](https://github.com/YashLohiya11/TwoLane/actions/workflows/release.yml).
- Each [release](https://github.com/YashLohiya11/TwoLane/releases/latest) lists the SHA-256 of its files. To compare, run
  `Get-FileHash TwoLane-Setup.exe` in PowerShell, in the folder you downloaded it to.
- Windows Defender found nothing in version 1.1.1. For more opinions, upload the installer to
  [VirusTotal](https://www.virustotal.com/).
- If you would rather not run an .exe, [run it from the code](#running-it-from-the-code).

Found a problem, or something that looks wrong? [Tell me](https://github.com/YashLohiya11/TwoLane/issues).

## How to use it

1. **Connect both.** Join your WiFi, plug in your phone with a USB cable, and turn on USB tethering on the phone.
2. **Turn off WiFi on the phone itself.** Otherwise the phone may pass on the same WiFi instead of its mobile data.
3. **Open TwoLane.** WiFi and Phone (USB) should both say "Connected".

Then choose a page at the top of the window.

### One file: when there is a download link

1. **Copy the link of the file.** On the website, right-click the download button and choose "Copy link".
2. **Press Paste, then Download.**

#### If it says the link opens a web page

Some websites only make the real link once the download starts:

1. Start the download in your browser.
2. Press Ctrl+J to see your downloads.
3. Right-click the download and choose "Copy download link".
4. Cancel it in the browser, and paste the link into TwoLane.

### Games and apps: for Steam and Epic

This part is new, and has been tried with one real game each: up to 350 Mbps over both connections with Epic, and up to
317 Mbps with Steam. If something goes wrong, [tell me](https://github.com/YashLohiya11/TwoLane/issues).

1. **Press Turn on.**
2. **For Epic, tick "Use both connections for Epic games too".** Steam doesn't need this.
3. **Press Open next to Steam or Epic Games.** If it is open already, press Restart.
4. **Start or resume a download there.** Keep TwoLane open until it is done.

Other game stores, like GOG Galaxy or Battle.net, should join in if you open them after turning this on. That hasn't
been tried yet.

Tick "Speed up all other programs too" for anything else that downloads over several connections at once. Apps from the
Microsoft Store can then take 20 seconds to go online, so untick it when you don't need it.

#### Why Epic needs a box of its own

Steam downloads a game through several connections, and TwoLane can send each one a different way. Epic uses a single
one for a whole game. That one goes the way Windows prefers, which is usually the phone.

With the box ticked, TwoLane looks at which parts of the game Epic will need next. It fetches some of them from Epic's
servers over the other connection, checks them, and puts them into the game's folder. Epic takes them from there and
checks them again.

- It works for new games, not for updates.
- It joins in once the first 20 MB have arrived, and leaves the very last parts to Epic. So small games gain little.
- Parts that are waiting take up to 3 GB on the disk until Epic has used them.
- Epic knows nothing about this, and a new version of Epic may put an end to it. When something looks different than
  expected, TwoLane stops helping and says so. The download itself goes on as usual.

## Good to know

- **Mobile data.** The phone's share comes out of your data plan. When both connections are equally fast, that is about
  half: 25 GB of a 50 GB game. Each page has a box to set a limit. After that, WiFi carries on alone.
- **Windows itself may prefer the phone.** While it is plugged in, your browser and everything else may use mobile data
  too. TwoLane's limits don't count that.
- **If one connection is much faster, there is little or nothing to gain.** Steam's connections are shared out evenly, so
  the slow side gets too many of them. A phone that did 360 Mbps alone still made 360 together with a 30 Mbps WiFi.
- **WiFi from a phone's hotspot uses mobile data too.** TwoLane can't tell, so the limit doesn't count it.
- **A slow phone rests.** If the phone adds less than a tenth to the speed of a file, TwoLane stops using it to save
  your data, and tries again now and then. It doesn't do that for games and apps.
- **Pausing.** You can pause a file, or close TwoLane, and resume later. If one connection drops, the other carries on.
- **Closing TwoLane while Steam or Epic is open.** They may still need it to go online. So it stays in the background
  until you close them.
- **What it changes in Windows.** While Games and apps is on, the proxy setting of Windows points to TwoLane. That is
  "Use setup script" under Settings, Network & internet, Proxy. Turning it off or closing TwoLane puts back what was
  there. After a crash, that happens the next time you open TwoLane or start Windows.
- **Networks that need a proxy.** If Windows is set up to use one already, TwoLane leaves it alone, and Games and apps
  can't be turned on.
- **WiFi with a login page.** Log in with your browser first.
- **Some websites can't send a file in parts.** Then only the faster connection is used, and pausing isn't possible.
- **VPN.** Downloads go around a VPN, not through it.
- **When something doesn't work.** `%APPDATA%\TwoLane\last-run.txt` lists which programs connected to which websites,
  and over which connection. It stays on your computer, and each run replaces it.

## What it can't speed up

One connection can't be split. So only downloads that use several get faster, and new games from Epic. That leaves out
YouTube and other streaming, playing online, video calls, and what your browser downloads by itself. Torrents and files
you have to be logged in for don't work either.

Bonding services like Speedify can combine connections for those too, because everything goes through their servers.
TwoLane has no servers in between. So it has no data limit of its own and no account, but it only helps with downloads.

## Running it from the code

You need Python 3.12 or newer, and nothing else:

```
pythonw TwoLane.pyw
```

`python tests/run.py` runs all the tests. They use a pretend website on your own computer, so they need no internet.

`python tests/compare.py` measures what you gain on your own connections, by downloading a 35 MB file over each of them
alone and then over both. At 15 Mbps that takes about a minute. It uses up to 75 MB of mobile data.

`python build.py` makes `TwoLane.zip`. It needs PyInstaller (`pip install pyinstaller==6.22.3`). With
[Inno Setup 6](https://jrsoftware.org/isinfo.php) it makes the installer too. The ones for download are
[made by GitHub](.github/workflows/release.yml) from the code on this page.

[docs/design.md](docs/design.md) explains how it works.

## License

[MIT](LICENSE): use it, change it and share it as you like. TwoLane has nothing to do with Valve or Epic Games.
