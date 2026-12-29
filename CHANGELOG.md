# Changelog

## 0.3.0 - not released yet

Breaking:

- The integration now signs in to SimpliSafe with its own login, through
  simplisafe-python, instead of borrowing the built-in SimpliSafe
  integration's login, data and devices (HACS review). After the update,
  Home Assistant asks you to sign in once. Options, saved pictures and entity
  IDs stay; the entities move to new camera devices of this integration.
- The built-in SimpliSafe integration is no longer needed.

Security:

- The SimpliSafe token is sent only to HTTPS SimpliSafe hosts. Links that
  hide another host, and redirects to other hosts, are refused.
- The timeline card's picture list checks that the user may read the camera.
- The privacy shutter rule now applies during alarms, entry and exit delays,
  and error, test or unknown states.
- More proxy headers are refused by the local stream URL.
- Dashboards load the timeline card only while the integration is set up.

Fixes:

- A failed snapshot no longer blocks live view for 60 seconds.
- Snapshots are always full width, so a small dashboard picture is never
  reused as the large one.
- Event pictures wait 60 seconds after SimpliSafe rate limits them.
- Browsers load the timeline card again whenever it changes. Its link now
  carries a hash of the card instead of the version number, which a cached
  copy could outlive.
- The timeline card shows new pictures at once, keeps an open picture open
  when the list reloads, and keeps the list after a paging error.
- Days to keep pictures is limited to 3650; larger values crashed the archive.
- A folder with an impossible date no longer stops pruning.
- Pruning deletes only the integration's own files and skips linked folders.
- Saved pictures get the usual file permissions instead of 0600.
- A bad stream token gets 404 instead of 500.
- The stream token is set up without overriding an internal Home Assistant
  method.

New:

- Diagnostics, without camera IDs, serial numbers, names or tokens.
- Reauthentication when SimpliSafe refuses the saved login.
- The device of a camera that is gone from the account can be deleted.
- Log lines when a camera goes offline and comes back.
- A camera's state updates when it goes offline or comes back, also when no
  WebRTC provider is set up.
- Event pictures need one request instead of two once the wide picture is
  known to work.
- The timeline card's picture viewer works with the keyboard and links to the
  full-size picture.
- The timeline card can be set up in the dashboard editor. Its entity list
  shows only this integration's entities.
- The timeline card shows "Today", "Yesterday" and the event types in the
  user's language. Its own text is in one table, ready for translations.
- Removal steps in the README, and a description of the days field.

Internal:

- Saved pictures belong to the config entry (`entry.runtime_data`). Only the
  stream tokens and the card's link stay in `hass.data`.
- `quality_scale.yaml` lists which Home Assistant quality rules are met.

## 0.2.2 - 2026-12-15

- Icon and categories for the Home Assistant Marketplace.

## 0.2.1 and earlier

See the commit history.
