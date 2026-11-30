# "Did you just fill up?" nudge with Home Assistant

When your phone stops at one of your saved fuel stations, May sends a push
notification: **"At Casey's? Tap to log your fill-up."** Tapping it opens
Quick Fuel Entry with the vehicle and station already chosen.

Home Assistant's phone app supplies the location; May does the matching. May
stays quiet if it nudged you in the last 3 hours or you logged a fill-up in
the last 6, so the automation can call it as often as it likes.

## What you need

- Push notifications turned on for your phone in May
  (Settings → Notifications → Push Notifications on This Device).
- Your stations saved **with a location**. Use **Find my station** in Quick
  Fuel Entry, or "I'm at this station" on the station form.
- The Home Assistant Companion app on your phone, with location allowed
  (*Always* on iPhone, so it can update in the background).
- A May API key: **Settings → API → Generate API key**.

## 1. Store the key in Home Assistant

In `secrets.yaml`:

```yaml
may_api_auth: "Bearer YOUR_MAY_API_KEY"
```

## 2. Add the REST command

In `configuration.yaml`, change the address to your May:

```yaml
rest_command:
  may_fillup_nudge:
    url: "https://car.example.com/api/v1/nudge/fill-up"
    method: post
    headers:
      Authorization: !secret may_api_auth
    content_type: "application/json"
    payload: >
      {"latitude": {{ latitude }}, "longitude": {{ longitude }}}
```

Restart Home Assistant, or reload YAML (Developer tools → YAML → REST commands).

## 3. Choose how Home Assistant notices the stop

### Option A: zones for your regular stations (most reliable on iPhone)

iPhones wake the Companion app reliably when you enter a **zone**. Create
one per station you use often (Settings → Areas, labels & zones → Zones):
name it starting with `Gas`, e.g. `Gas Casey's Main St`, put it on the
station and set the radius to about 75 m.

```yaml
automation:
  - alias: "May: fill-up nudge (zones)"
    triggers:
      - trigger: state
        entity_id: device_tracker.YOUR_PHONE
        for: "00:02:00"            # stayed at least 2 minutes
    conditions:
      - condition: template
        value_template: "{{ trigger.to_state.state.startswith('Gas') }}"
    actions:
      - action: rest_command.may_fillup_nudge
        data:
          latitude: "{{ state_attr('device_tracker.YOUR_PHONE', 'latitude') }}"
          longitude: "{{ state_attr('device_tracker.YOUR_PHONE', 'longitude') }}"
```

### Option B: every location update (no zones to create)

This works with any saved station. On iPhone it depends on the app getting
a location update while you are stopped, so it can occasionally miss.

```yaml
automation:
  - alias: "May: fill-up nudge (any station)"
    triggers:
      - trigger: state
        entity_id: device_tracker.YOUR_PHONE
        attribute: latitude
    actions:
      - action: rest_command.may_fillup_nudge
        data:
          latitude: "{{ state_attr('device_tracker.YOUR_PHONE', 'latitude') }}"
          longitude: "{{ state_attr('device_tracker.YOUR_PHONE', 'longitude') }}"
```

Replace `device_tracker.YOUR_PHONE` with your phone's tracker, which you
can find under Settings → Devices & services → Entities.

## 4. Test it

From Developer tools → Actions, run `rest_command.may_fillup_nudge` with
the coordinates of a saved station:

```yaml
action: rest_command.may_fillup_nudge
data:
  latitude: 41.8802
  longitude: -87.6300
```

May answers with JSON that says what happened:

| `reason` | Meaning |
|---|---|
| `sent` | The push went out. |
| `no_station_nearby` | No saved station within 150 m. Save the station with a location. |
| `recently_nudged` | A nudge was sent in the last 3 hours. |
| `already_logged` | A fill-up was logged in the last 6 hours. |
| `no_push_devices` | Push is not enabled on any of your devices. |

To see the reply in Home Assistant, add `response_variable: result` to the
action and look at `result.content`.
