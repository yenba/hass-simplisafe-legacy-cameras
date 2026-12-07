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

The integration uses the built-in SimpliSafe integration for the login, the
systems, and the camera devices. It has no login and no configuration of its
own. It adds a camera entity to each device that the built-in integration made.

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

A request for a picture opens the privacy shutter. For this reason, the
integration takes no snapshot in an arming mode in which your shutter
configuration is closed. Live view does not look at the shutter. Live view
starts only when you open the camera or when "Preload stream" is on.

If a request fails, the integration waits 60 seconds before it asks
SimpliSafe again. SimpliSafe sends HTTP 403 when it limits the number of
requests. The integration also waits 60 seconds after a 403.

The built-in integration already supplies motion and doorbell events. This
integration adds no events.

## Requirements

You need:

- Home Assistant 2026.12 or newer.
- The built-in SimpliSafe integration, set up for a V3 system.
- go2rtc, which is part of the default configuration of Home Assistant.

go2rtc and Home Assistant must run on the same machine, as they do on Home
Assistant OS. The integration does not work in these setups:

- go2rtc on a different machine or in a separate container (`go2rtc: url:`).
- `http: server_host` set to an address that is not `127.0.0.1`.
- `http: ssl_peer_certificate` (client certificates).

## Install

1. Add this repository and install it.

   [![Open your Home Assistant instance and open this repository.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=yenba&repository=hass-simplisafe-legacy-cameras&category=integration)

   If the button does not work for you, use one of these methods:

   - Marketplace: go to Settings → Marketplace → Add from link. Enter
     `https://github.com/yenba/hass-simplisafe-legacy-cameras`, then select
     Install. The first time, Home Assistant asks you to connect GitHub.
   - HACS: go to HACS → Custom repositories. Add the same URL with the type
     Integration. Download it, then restart Home Assistant.
   - Manual: copy `custom_components/simplisafe_legacy_cameras` into the
     `config/custom_components` folder of Home Assistant. Then restart Home
     Assistant.

2. Add the integration. You do not have to enter anything. The integration
   uses the login of the built-in SimpliSafe integration.

   [![Open your Home Assistant instance and start setting up SimpliSafe Legacy Cameras.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=simplisafe_legacy_cameras)

   <sub>You can also go to Settings → Devices & services → Add integration, and
   select SimpliSafe Legacy Cameras.</sub>

3. Open the camera entity on the SimpliSafe device of your camera to watch
   live.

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

This integration never logs your SimpliSafe token or the local stream URL.
The stream logs of Home Assistant hide the token of the local URL. Other logs,
such as the go2rtc logs, can show it. The token only works on the Home
Assistant machine and changes at each restart.

Before you share a log, remove the local stream token. Also remove personal
details, such as camera names.

## Development

To run the checks and the tests, use these commands:

```bash
uv sync
uv run ruff check .
uv run pytest
```

All test data is made up. None of it comes from a real SimpliSafe account.

## Credits and license

The media server requests, the JPEG frame extraction, and the snapshot timing
come from
[homebridge-simplisafe3](https://github.com/homebridge-simplisafe3/homebridge-simplisafe3)
(MIT). See [NOTICE](NOTICE).

SimpliSafe does not support or endorse this project. The project uses the
unofficial API of SimpliSafe, which can change at any time.

This project uses the [MIT license](LICENSE).
