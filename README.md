<picture>
  <source media="(prefers-color-scheme: dark)" srcset="custom_components/boneio/brand/dark_logo@2x.png">
  <img src="custom_components/boneio/brand/logo@2x.png" alt="boneIO" width="292">
</picture>

# boneIO Black for Home Assistant

A Home Assistant custom integration for boneIO Black controllers.
It connects to a controller over its native API and exposes its devices as Home Assistant entities.

## Requirements

- Home Assistant 2026.12 or newer.
- A boneIO Black controller running application 1.7 or newer, with the native API turned on: switch it on in the controller's panel, under Settings → Home Assistant.
- Home Assistant must be able to reach the controller on its HTTPS port (8443 by default).

## Installation

Home Assistant has had a built-in Marketplace since 2026.11. Until this integration is in its catalogue, add it from its repository link:

1. Open Settings → Marketplace and choose "Add from link" (the dialog is titled "Add from a GitHub link").
2. Enter `boneIO-eu/ha-boneio-integration` and choose Add. If it asks for the type, choose "Integration".
3. The first time, the Marketplace asks once to connect a GitHub account with a device code. Follow the steps it shows.
4. Open the repository in the Marketplace and choose "Install".
5. Choose "Restart Home Assistant".
6. Open Settings → Devices & services → "Add integration" and pick "boneIO Black".

To install by hand instead, copy the `custom_components/boneio` folder into the `custom_components` folder of your Home Assistant configuration, then restart Home Assistant.

Documentation: https://boneio.eu/en/docs/black/current/install/home-assistant-integration

## Adding a controller

Go to Settings → Devices & services → Add integration → boneIO Black, or accept the controller when Home Assistant discovers it on the network. Without discovery, enter its address and port.

1. In the controller's panel open Settings → Home Assistant and choose "Pair Home Assistant". The panel shows a pairing code (`HA-xxxxx-xxxxx-xxxxxx`), valid for 10 minutes and for one use.
2. In Home Assistant enter the controller's address and port and paste the code. A discovered controller asks only for the code.
3. The controller is added. The code proves both sides to each other, so no password is typed into Home Assistant and nothing has to be compared by eye.

The comparison code that the panel also shows is not the pairing code; pasting it gives an error.

If you installed your own certificate on the controller, enter the name from the certificate as the address, and the controller is added under that name.

A controller whose application is too old to pair with a code answers with "update the boneIO Black application on it".

Each controller is its own entry. When one is added and others have been discovered, Home Assistant offers the next one right away.

## What appears

- One device per controller, the devices reached through it (Modbus, CAN input controller) and a device for each output, input and so on.
- When a device is first added, its area is taken from the controller. Set the areas on the controller before pairing: an entity's `entity_id` takes the area at the moment it is created.
- Platforms in this version: switch, light, cover, valve, binary sensor, sensor, number, select, button, event, update, climate, water heater and alarm control panel.
- The alarm control panel takes its code as text and the controller checks it. A wrong code leaves the panel as it was, with no error.

## MQTT discovery

If MQTT discovery and this integration are both active for the same controller, every entity appears twice. Use one of the two. The guide "MQTT or the integration?" helps to choose: https://boneio.eu/en/docs/black/current/install/mqtt-or-integration

## Keys

The API key lasts a year and is renewed by the integration on its own.

- If you remove an entry in Home Assistant, revoke its key in the controller's panel (Settings → Home Assistant); the integration cannot do it.
- If adding fails after the key was made, Home Assistant says so and names the key to remove in the controller's panel. The same applies to a key left by an unfinished re-authentication.

## When the key is revoked or the certificate changes

Home Assistant asks to authenticate the controller again. Get a new pairing code in the controller's panel (Settings → Home Assistant → "Pair Home Assistant") and enter it. The code also vouches for a new certificate authority, so nothing else is compared, and the new authority is saved.

A certificate error while running sets the entry up again, and Home Assistant retries by itself until the controller answers.

## Changing the address

Settings → Devices & services → boneIO Black → the entry's menu → Reconfigure. Only the address is changed, with the key the entry already has. If the controller at the new address has another certificate authority, a pairing code is asked for. If a different controller answers, nothing is changed.

## Areas

- The area of a device set in Home Assistant is sent to its controller for outputs, groups, covers and inputs. The controller's own area and the areas of its other devices (Modbus, CAN, irrigation, templates) stay in Home Assistant.
- Clearing the area of an input's device is not sent: on the controller it would remove the input's own device for good. Such an area stays on the controller.
- A rename of an area goes both ways, to every controller that has that area. When the controller renames an area to a name another Home Assistant area already has, its devices move into that area instead.
- The first start after updating to this version sends nothing: both sides are taken as they are.
- A change made on one side while the other was away (the connection was lost, Home Assistant restarted, the entry was set up again, the controller restarted) is carried over once they are connected again.
- When both sides changed the same thing while apart, the value in Home Assistant is kept and sent to the controller.
- A controller that comes back without its areas, for example after its configuration was restored, clears the areas of its devices in Home Assistant.
- An area deleted on the controller clears the area of its devices in Home Assistant. An area deleted in Home Assistant clears them on the controller, where the empty area stays.
- A change of a device's area that the controller refuses or does not answer is not repeated, so the two sides then differ until the next change. The log has a warning and the device is listed in the entry's diagnostics. A refused rename is warned about and not listed. A rename refused because the controller already has an area of that name sends the devices into that area instead, without a warning. A refusal for too many changes at once is retried after a minute.
- The names of all Home Assistant areas are sent to the controller after every connection and whenever an area changes. Its panel offers the ones it does not have for import (Settings → Areas, and the area list of a device's form); nothing is added there until someone picks it. A controller from before this does not take the list and is sent nothing.
- One switch per controller, in the entry's options, turns sending off. With it off, nothing is sent to that controller, the list of areas neither, renames of its areas are not taken from it, and a device it moves still moves in Home Assistant. Turning it on again does not send what was changed while it was off.

## Cleaning up

When the controller no longer reports some entities, Home Assistant offers a repair that lists them. The form names ten entities and counts the rest. It deletes only what it listed, after you confirm. Entities of Modbus and CAN devices are never listed. Deleting removes the entities from Home Assistant. What was already recorded stays in the database under the same entity IDs until Home Assistant's usual retention removes it.

## Alarms of the controller

While the controller's supply voltage is too low for its relays, or the controller has been too hot for an hour, Home Assistant shows an issue in Settings → Repairs. It goes by itself with the alarm. The controller's diagnostic sensors "Supply voltage" and "Overheating" say the same to automations. It needs a controller application that has these sensors (1.7 builds).

## What switched it?

When the controller knows what changed an entity, the logbook says so next to the change, as "triggered by ...". For a cause that is no entity, the line is the cause itself, for example "triggered by web panel".

- A wall button: an entity the button switched is "triggered by" the button's event entity. The limits: outputs of remote devices (ESPHome, WLED, Zigbee2MQTT, MQTT remote devices) take their state from the device's own report and show no cause. An input that has no event entity in the integration (an input of an MQTT remote device, a binary sensor, an input hidden from Home Assistant) shows as `input <name> (<click>)`.
- A command from Home Assistant: the Home Assistant user, as before.
- Other causes the controller knows: "triggered by" one of these texts: `schedule` with the schedule's name, `timer` (the automatic switch-off after a set time), `web panel`, `MQTT command`, `interlock`, `MCP`, or, for an input that has no event entity in Home Assistant, `input` with its name and the click type, for example `input Kitchen button (single)`. The entry's name follows, as "on <controller name>".

The controller does not know the cause of a change made on a remote device itself, of an output of a CAN slave switched from the master, or of a change driven by a thermostat or Loxone. The entry then shows no cause. For the alarm, a zone that triggers it at once shows its input. With an entry delay only the pending state shows it; the alarm that follows and the automatic disarm show no cause.

This needs a controller application that sends causes (1.7 builds that have this feature). With an older application everything works as before, only without causes.

Each cause that is not a button also adds one `boneio_cause` line of its own to the main logbook. The logbook's own `exclude:` takes entities, domains and entity globs, not event types, so it cannot hide these lines. The recorder can leave the event out:

```yaml
recorder:
  exclude:
    event_types:
      - boneio_cause
```

With the event left out of the recorder, the "triggered by" text of those causes disappears too, because the logbook finds the cause through the recorded event. Button and Home Assistant user causes are not affected.

Checked on a controller with Home Assistant 2026.12.2, with the press simulated on the CAN bus. A press by hand is still to be done.

## Diagnostics

Diagnostics hide the key and the certificate authority, and list the devices whose areas differ between Home Assistant and the controller.

## License

See the license file.
