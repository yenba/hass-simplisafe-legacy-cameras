# SimpliSafe Legacy Cameras

A Home Assistant custom integration that adds live view and snapshots to
SimpliSafe cameras that use SimpliSafe's older media server.

> Status: early testing. Live view and snapshots work on a Video Doorbell Pro.
> Reports from other cameras are welcome.

## Which cameras this is for

Each SimpliSafe camera reports the streaming service that it uses. This
integration adds cameras that report `simplisafe` or that report nothing.
These are usually the original SimpliCam (SS001, SS003) and the Video Doorbell
Pro (SS002).

Cameras that report `mist` (LiveKit) or `kvs` (AWS Kinesis) use a different
service. For those cameras, use
[SimpliRTC](https://github.com/gilliginsisland/hass-simplirtc). You can install
both integrations. Each one skips the cameras that the other adds.

To see what your cameras report, download the diagnostics of the built-in
SimpliSafe integration. Look for `webRTCProvider` under each camera.

## How it works

The integration signs in to SimpliSafe on its own, with
[simplisafe-python](https://github.com/bachya/simplisafe-python), the library
that the built-in SimpliSafe integration also uses. It keeps its own refresh
token, makes a device for each camera, refreshes the systems every 30 seconds
for camera status and alarm state, and listens to SimpliSafe's websocket for
motion and doorbell events. It does not read anything from the built-in
SimpliSafe integration, which you can keep, remove or never set up.

Live view:

1. SimpliSafe's media server sends H.264 video and AAC audio as FLV. Each
   request must include your SimpliSafe login token.
2. go2rtc and the stream integration of Home Assistant cannot add that token.
   This integration gives each camera a local URL that relays the stream.
3. The local URL holds a random token that changes at each restart. The URL
   only answers requests that come directly from the same machine, not
   through a proxy.
4. All viewers of a camera share one connection to SimpliSafe. go2rtc changes
   the stream to WebRTC for your browser or phone. Nothing is re-encoded.

Snapshots come from the MJPEG feed of the camera. Dashboards ask for a new
picture every few seconds. The integration keeps each picture for 60 seconds,
so the camera does not wake up for each request.

Snapshots are always taken at full width. Home Assistant makes them smaller
when a dashboard asks for a smaller picture.

A request for a picture opens the privacy shutter. For this reason, the
integration takes no snapshot in an arming mode in which your shutter
configuration is closed. Some system states do not say which mode applies:

- During an alarm, an entry delay or an exit delay, the system can be armed
  home or away. The integration takes a snapshot only if the shutter is open
  in both home and away.
- In an error, test or unknown state, the integration takes a snapshot only
  if the shutter is open in off, home and away.

Live view does not look at the shutter. Live view starts only when you open
the camera or when "Preload stream" is on. With "Preload stream" on, the
connection to SimpliSafe stays open all the time, so the privacy shutter can
stay open too.

If a snapshot fails, the integration waits 60 seconds before it asks for
another snapshot. If live view fails, it waits 60 seconds before it starts
live view again. A failed snapshot does not stop live view. SimpliSafe sends
HTTP 403 when it limits the number of requests. After a 403, snapshots, live
view and event pictures all wait 60 seconds.

For each motion and doorbell event, the integration gets the picture that
SimpliSafe saves:

- A "Last motion" image entity on each camera, and a "Last ring" image entity
  on each doorbell. SimpliSafe needs 20 to 60 seconds to save a picture, so
  the image changes about that long after the event.
- SimpliSafe sends these pictures at 320×180 unless asked for a size. The
  integration asks for 1280 wide (1280×720 on a Video Doorbell Pro) and keeps
  the smaller picture only if that fails. After the first picture, it
  remembers whether the wide picture works, so each event needs one request.
- If you turn it on, the integration keeps every picture in the media folder of
  Home Assistant for the number of days that you choose. See
  [Event pictures and timeline](#event-pictures-and-timeline).

## Requirements

You need:

- Home Assistant 2026.12 or newer.
- A SimpliSafe account with a V3 system.
- go2rtc, which is part of the default configuration of Home Assistant.

go2rtc and Home Assistant must run on the same machine, as they do on Home
Assistant OS. The integration does not work in these setups:

- go2rtc on a different machine or in a separate container (`go2rtc: url:`).
- `http: server_host` set to an address that is not `127.0.0.1`.
- `http: ssl_peer_certificate` (client certificates).

Not tested yet: Home Assistant that serves HTTPS itself (`http:
ssl_certificate`). The local stream URL is then `https://127.0.0.1`, and the
certificate is not for that address. Home Assistant's own stream worker skips
the certificate check, but go2rtc may refuse the connection. Then live view
uses HLS instead of WebRTC, or does not start. If you use HTTPS this way,
please report what happens in an issue. HTTPS through a reverse proxy or Home
Assistant Cloud is not affected.

## Install

1. Add this repository and install it.

   [![Open your Home Assistant instance and open this repository.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=yenba&repository=hass-simplisafe-legacy-cameras&category=integration)

   If the button does not work for you, use one of these methods:

   - Marketplace: go to Settings → Marketplace → Add from link. Enter
     `https://github.com/yenba/hass-simplisafe-legacy-cameras`, then select
     Install. The first time, Home Assistant asks you to connect GitHub.
   - Manual: copy `custom_components/simplisafe_legacy_cameras` into the
     `config/custom_components` folder of Home Assistant. Then restart Home
     Assistant.

2. Add the integration and sign in to SimpliSafe. The form gives you a
   SimpliSafe sign-in link. After you sign in, the page tries to open the
   SimpliSafe app and shows an error. Copy the code after `code=` from the
   address it tried to open, and paste it into the form. Each code works only
   once. The
   [SimpliSafe integration's documentation](https://www.home-assistant.io/integrations/simplisafe#getting-an-authorization-code)
   shows where to find the code in each browser. This login is separate from
   the built-in SimpliSafe integration's.

   [![Open your Home Assistant instance and start setting up SimpliSafe Legacy Cameras.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=simplisafe_legacy_cameras)

   <sub>You can also go to Settings → Devices & services → Add integration, and
   select SimpliSafe Legacy Cameras.</sub>

3. Open the camera entity on your camera's device to watch live.

### Upgrading from 0.2.x

Versions up to 0.2.x borrowed the built-in SimpliSafe integration's login.
After you update, Home Assistant asks you to sign in to SimpliSafe once
(Settings → Devices & services shows "Reconfigure" on SimpliSafe Legacy
Cameras). Your options and saved pictures stay the same, and so do the camera
and event picture entities. The entities move from the built-in integration's
camera devices to new devices of this integration, so set their area again if
you had one.

## Remove

1. Go to Settings → Devices & services → SimpliSafe Legacy Cameras. Select
   the three dots, then Delete. The camera entities and the event picture
   entities, and the camera devices, go away. The built-in SimpliSafe
   integration, if you use it, is not affected.
2. Remove a timeline card from your dashboards. Without the integration, the
   card shows an error.
3. Uninstall the files. In the Marketplace, open SimpliSafe Legacy Cameras and
   select Remove. If you copied the files by hand, delete
   `config/custom_components/simplisafe_legacy_cameras`. Then restart Home
   Assistant.
4. Saved event pictures stay in the `simplisafe_legacy_cameras` folder of your
   media folder. Delete that folder if you do not want them.

## Event pictures and timeline

The integration does not keep old event pictures until you turn this on:

1. Go to Settings → Devices & services → SimpliSafe Legacy Cameras.
2. Select Configure. Enter the number of days to keep pictures. 0 keeps none.
   The most is 3650 days (10 years).

The pictures go into `media/simplisafe_legacy_cameras/<camera>/<date>/` in the
media folder of Home Assistant. You can see them in Media → My media. Each
night after midnight, the integration deletes the days that are older than the
number of days that you chose. It deletes only its own picture files. Other
files that you put in these folders stay, and folders that are links to other
places are not changed. If you set the number to 0 later, the pictures that
are already saved stay until you delete them.

To scroll back through the pictures on a dashboard, add the timeline card. The
integration supplies the card, so you do not have to install it separately:

```yaml
type: custom:simplisafe-timeline-card
entity: camera.front_door_camera   # any entity of this integration
title: Front door activity          # optional; "" shows no title
```

You can also add it in the dashboard editor: search for "SimpliSafe event
timeline". The card's settings show in the editor, and the entity list shows
only the entities of this integration.

The card uses the language of your Home Assistant profile for dates. Its own
text is in English. In another language, the names of the event types come
from Home Assistant.

The card shows the newest pictures first, grouped by day. Scroll down for older
pictures. Select a picture to see it at full size. Press Escape or select
Close to go back. A new picture shows in the card as soon as it is saved.

The card asks for the pictures with your Home Assistant login. A user who is
not allowed to see the camera entity gets no pictures.

## Troubleshooting

To get debug logs, select "Enable debug logging" on the page of the
integration. You can also add this to `configuration.yaml`:

```yaml
logger:
  logs:
    custom_components.simplisafe_legacy_cameras: debug
```

To read the logs, use this button:

[![Open your Home Assistant instance and show your logs.](https://my.home-assistant.io/badges/logs.svg)](https://my.home-assistant.io/redirect/logs/)

For a bug report, download the diagnostics of this integration: on the page of
the integration, open the menu (⋮) and select "Download diagnostics". They do
not include camera IDs, serial numbers, names, or tokens.

If SimpliSafe refuses the saved login, Home Assistant asks you to sign in
again. If SimpliSafe cannot be reached at startup, Home Assistant tries again
later.

This integration never logs your SimpliSafe token or the local stream URL.
The stream logs of Home Assistant hide the token of the local URL. Other logs,
such as the go2rtc logs, can show it. The token only works on the Home
Assistant machine and changes at each restart.

Before you share a log, remove the local stream token. Also remove personal
details, such as camera names.

## Development

To run the checks and the tests, use these commands:

```bash
uv sync --locked
uv run ruff check .
uv run ruff format --check .
uv run pytest
uv run --with mypy mypy custom_components
```

The tests use `pytest-homeassistant`, the test package of Home Assistant. Its
version in `pyproject.toml` is the Home Assistant version that the tests use.
Keep it at or above the minimum in `hacs.json`.

All test data is made up. None of it comes from a real SimpliSafe account.

To report a security problem, see [SECURITY.md](SECURITY.md). Changes are in
[CHANGELOG.md](CHANGELOG.md).

## Credits and license

The media server requests, the JPEG frame extraction, and the snapshot timing
come from
[homebridge-simplisafe3](https://github.com/homebridge-simplisafe3/homebridge-simplisafe3)
(MIT). See [NOTICE](NOTICE).

SimpliSafe does not support or endorse this project. The project uses the
unofficial API of SimpliSafe, which can change at any time.

This project uses the [MIT license](LICENSE).
