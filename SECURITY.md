# Security

This integration handles the login token of a SimpliSafe account and live
camera video. Please report security problems privately.

## Report a problem

1. Go to the Security tab of this repository and select "Report a
   vulnerability". Only the maintainer can see the report.
2. If that button is missing, open an issue that only says that you have a
   security report. Do not put details in the issue. The maintainer will
   reply with a private way to send them.

Please include the version of the integration, the version of Home
Assistant, and the steps to see the problem. Do not include your SimpliSafe
token, camera IDs, or other personal details.

## Supported versions

Only the newest release gets fixes.

## What the integration protects

- The integration's SimpliSafe refresh token is kept in Home Assistant's
  config entry storage, as the built-in SimpliSafe integration keeps its own.
  It is never logged or put in diagnostics.
- The SimpliSafe token is sent only to HTTPS SimpliSafe hosts. Redirects to
  other hosts are refused.
- The local stream URL answers only requests from the same machine that do
  not come through a proxy, and only with a random token that changes at each
  restart.
- The timeline card's picture list needs a Home Assistant login and checks
  that the user may read the camera entity.
