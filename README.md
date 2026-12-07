# SimpliSafe Legacy Cameras

A Home Assistant custom integration that adds **live view** and **snapshots** to
SimpliSafe cameras that stream from SimpliSafe's older media server.

> **Status: early testing.** Automated tests pass, but it has not yet been
> confirmed on real SimpliSafe hardware. Reports from any camera are welcome.

## Which cameras this is for

Each SimpliSafe camera reports which streaming service it uses. This
integration handles cameras that report `simplisafe`, or that report nothing.
These are typically the original SimpliCam (SS001, SS003) and the Video
Doorbell Pro (SS002).

Cameras that report `mist` (LiveKit) or `kvs` (AWS Kinesis) use WebRTC and are
**not** handled here. For those, use
[SimpliRTC](https://github.com/gilliginsisland/hass-simplirtc). The two
integrations can be installed together: each one only adds cameras the other
skips.

To see what your cameras report, download the diagnostics of the built-in
SimpliSafe integration and look for `webRTCProvider` under each camera.

## How it works

- It uses Home Assistant's **built-in SimpliSafe integration** for the login,
  your systems and the camera devices. It has no login or settings of its own,
  and it adds its camera entity to the device the built-in integration already
  made.
- **Live view:** SimpliSafe's media server sends H.264 video and AAC audio as
  FLV, and needs your SimpliSafe login token on every request. Home Assistant's
  stream and go2rtc integrations cannot add that token, so this integration
  gives each camera a local URL that relays the stream. The URL holds a random
  token that changes every restart, and it only answers requests from the same
  machine (`127.0.0.1`). go2rtc then turns the stream into WebRTC for your
  browser or phone; nothing is re-encoded by this integration.
- **Snapshots** come from the camera's MJPEG feed. Dashboards ask for a new
  picture every few seconds, so one picture is reused for 60 seconds so the
  camera isn't woken each time.
- **Privacy shutter:** asking for a picture while the shutter is closed would
  open it, so no snapshot is taken in an arming mode where your shutter
  setting is closed. Live view does not check the shutter: it starts only
  when something asks for the stream, such as you opening the camera or the
  camera's "Preload stream" option.
- After a failure, and after SimpliSafe refuses a request (HTTP 403, usually
  rate limiting), it waits 60 seconds before asking again.
- Motion and doorbell events are already provided by the built-in integration,
  so this integration does not add any.

## Requirements

- Home Assistant 2026.12 or newer, with the built-in **SimpliSafe**
  integration set up for a V3 system.
- go2rtc, which is part of Home Assistant's default configuration, for WebRTC
  live view.
- go2rtc and Home Assistant must run on the same machine (as on Home Assistant
  OS), since the relay only answers local requests.

## Install

### HACS (custom repository)

1. In HACS, open the menu, choose **Custom repositories**, and add this
   repository's URL with the type **Integration**.
2. Install **SimpliSafe Legacy Cameras** and restart Home Assistant.
3. Go to **Settings → Devices & services → Add integration** and choose
   **SimpliSafe Legacy Cameras**.

### Manual

Copy `custom_components/simplisafe_legacy_cameras` into your Home Assistant
`config/custom_components` folder, restart, then add the integration as in
step 3 above.

## Troubleshooting

Turn on debug logging for this integration:

```yaml
logger:
  logs:
    custom_components.simplisafe_legacy_cameras: debug
```

This integration never logs your SimpliSafe token or the local stream URL.
Home Assistant's stream and go2rtc logs may show the local URL; its token only
works from the Home Assistant machine itself and changes every restart. Check
any log for personal details (such as camera names) before you share it.

## Development

```bash
uv sync
uv run ruff check .
uv run pytest
```

All test data is made up and doesn't come from a real SimpliSafe account.

## Credits

The media server requests, JPEG frame extraction and snapshot timing are
ported from [homebridge-simplisafe3](https://github.com/homebridge-simplisafe3/homebridge-simplisafe3)
(MIT). See [NOTICE](NOTICE).

This project is not affiliated with or endorsed by SimpliSafe. It uses
SimpliSafe's unofficial API, which can change without notice.

## License

[MIT](LICENSE)
