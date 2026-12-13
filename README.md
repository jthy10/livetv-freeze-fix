# livetv-freeze-fix

Stops live TV from freezing when the antenna signal has a short dip.

It's a small proxy that sits between your TV server (Tvheadend) and your media
server (Jellyfin) and throws away the packets your tuner already marked as
damaged. One Python file, no dependencies, no re-encoding.

The script and service are called `ts-tei-filter`, after the error flag they look
for (TEI) in the TV stream (TS).

## Is this your problem?

- Live TV plays fine for a few minutes or more, then the picture freezes
- It never recovers by itself, but stopping and starting it fixes it right away
- The picture looks good the rest of the time
- The stream is being transcoded

To confirm it, look at the ffmpeg log of a stream that froze (in Jellyfin:
Dashboard > Logs, the `FFmpeg.Transcode-*` files). The giveaway is `dup=`
jumping by thousands between two lines:

```
frame=48129 fps= 60 time=00:13:20.06 dup=20     drop=0 speed=0.999x
frame=48406 fps= 60 time=00:13:20.10 dup=178792 drop=0 speed=0.999x
```

If `dup=` stays small, you have a different problem and this won't help.

## What goes wrong

Over-the-air TV is sent as 188-byte MPEG-TS packets. When the signal dips, the
tuner can't repair some of them. It sets a flag on those, the transport error
indicator (TEI), and Tvheadend's `pass` profile hands them on as they are.

Some packets carry timestamps. In the log above, one timestamp came through
about 2^28 ticks too high, which is what a single flipped bit does. That's
roughly 50 minutes in the future. ffmpeg believed it and filled the gap with
178,772 copies of the same frame, and the player sat on a frozen picture.

Dropping the flagged packets first means ffmpeg never sees the bad timestamp.

| 30-second capture, one timestamp bit flipped | Duplicate frames |
|---|---|
| ffmpeg, `-fflags +igndts` (Jellyfin's command) | 178,778 |
| ffmpeg, `-fflags +igndts+discardcorrupt` | 178,779 |
| ffmpeg, `-fflags +igndts`, after dropping flagged packets | 3 |

## Install

You need Python 3.8 or newer and systemd. Run this on the machine that runs
Tvheadend and Jellyfin:

```sh
git clone https://github.com/jthy10/livetv-freeze-fix
cd livetv-freeze-fix
sudo install -m 755 ts_tei_filter.py /usr/local/bin/
sudo install -m 644 ts-tei-filter.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ts-tei-filter
```

It listens on `127.0.0.1:9983` and reads from Tvheadend at
`http://127.0.0.1:9981`. To change that, edit `ExecStart` in the service file.

Check that it works. This should print your channels, with `9983` in the URLs:

```sh
curl "http://127.0.0.1:9983/playlist/channels.m3u?profile=pass"
```

## Point Jellyfin at it

1. Dashboard > Live TV, edit your M3U tuner
2. Change the port in the URL from `9981` to `9983`:
   `http://127.0.0.1:9983/playlist/channels.m3u?profile=pass`
3. Save, then run **Refresh Guide**

Leave the XMLTV guide URL as it is.

**Jellyfin will treat the channels as new ones**, because it builds channel IDs
from the URL. Set up channel favorites and scheduled recordings again after
switching.

To undo it, change the port back, refresh the guide, and run
`sudo systemctl disable --now ts-tei-filter`.

## See what it's doing

```sh
journalctl -u ts-tei-filter -f
```

Each stream logs a line when it ends:

```
stop /stream/channelid/123456: 329417 packets, 46 damaged dropped, 0 bytes skipped
```

A few dropped packets are normal with an antenna. Thousands means the signal
needs work.

## Options

| Option | Default | |
|---|---|---|
| `--upstream` | `http://127.0.0.1:9981` | TV server to read from |
| `--listen` | `127.0.0.1` | Address to listen on |
| `--port` | `9983` | Port to listen on |
| `--timeout` | `30` | Seconds to wait for data from the TV server |
| `-v` | off | Log every request |

**Be careful with `--listen 0.0.0.0`.** The proxy has no login of its own, and
Tvheadend sees every request as coming from the proxy's machine. If Tvheadend
allows that address without a password, so does the proxy.

## Limits

- It doesn't improve reception. You'll still see a short glitch when the signal
  dips; it just shouldn't turn into a permanent freeze.
- It only drops packets the tuner flagged. If a timestamp is wrong in a packet
  with no flag, it passes through.
- Tested with Tvheadend, Jellyfin and an ATSC tuner (Hauppauge WinTV-DualHD).
  Other servers may work if the playlist and the streams use the same host and
  port. HDHomeRun uses a separate port for streams, so it won't work directly.

## Reproduce it

`flip_timestamp.py` damages one timestamp in a capture, the same way a bad
signal does. You need the PID of the video stream, which `ffprobe` shows in
brackets (for example `[0x31]`).

```sh
timeout 30 curl -o good.ts "http://127.0.0.1:9981/stream/channelid/123456?profile=pass"
python3 flip_timestamp.py good.ts bad.ts 0x31
ffmpeg -fflags +igndts -i bad.ts -copyts -c:v libx264 -preset ultrafast -c:a aac -f hls out.m3u8
```

Watch `dup=` climb. It writes a lot of segments, so run it in an empty folder.

Run the tests with `python3 -m unittest`.

## License

MIT
