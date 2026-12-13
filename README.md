# boneIO Black for Home Assistant

A Home Assistant custom integration for boneIO Black controllers.
It connects to a controller over its native API and exposes its devices as Home Assistant entities.

## Requirements

- Home Assistant 2026.12 or newer.
- A boneIO Black controller running application 1.7 or newer, with the native API turned on: set `native_api: enabled: true` in its configuration and restart the controller.
- Home Assistant must be able to reach the controller on its HTTPS port (8443 by default).

## Installation

Copy the `custom_components/boneio` folder into the `custom_components` folder of your Home Assistant configuration, then restart Home Assistant.

## Adding a controller

Go to Settings → Devices & services → Add integration → boneIO Black, or accept the controller when Home Assistant discovers it on the network. Without discovery, enter its address and port.

1. Home Assistant shows a comparison code. Open the controller's panel, go to Settings → Home Assistant and check that it shows exactly the same code. Continue only if it does, and tick the box to confirm: without it the form answers with an error.
2. Enter the user name and password of an administrator of the controller. They are used once to make an API key and are not stored.
3. The controller is added.

If you installed your own certificate on the controller, there is no code to compare: enter the name from the certificate as the address, and the controller is added under that name.

Each controller is its own entry. When one is added and others have been discovered, Home Assistant offers the next one right away.

## What appears

- One device per controller, the devices reached through it (Modbus, CAN input module) and a device for each output, input and so on.
- When a device is first added, its area is taken from the controller. Set the areas on the controller before pairing: an entity's `entity_id` takes the area at the moment it is created.
- Platforms in this version: switch, light, cover, valve, binary sensor, sensor, number, select, button, event, update, climate, water heater and alarm control panel.
- The alarm control panel takes its code as text and the controller checks it. A wrong code leaves the panel as it was, with no error.

## MQTT discovery

If MQTT discovery and this integration are both active for the same controller, every entity appears twice. Use one of the two.

## Keys

The API key lasts a year and is renewed by the integration on its own.

- If you remove an entry in Home Assistant, revoke its key in the controller's panel (Settings → Home Assistant); the integration cannot do it.
- If adding fails after the key was made, Home Assistant says so and names the key to remove in the controller's panel. The same applies to a key left by an unfinished re-authentication.

## When the key is revoked or the certificate changes

Home Assistant asks to authenticate the controller again. If the controller's certificate authority changed, it shows the old and the new comparison code (only one of them when the trust mode changed: its own authority or a certificate installed by the owner). Compare the new code with the controller's panel and tick the box. The administrator's password is asked only after that, and is used once and not stored.

A certificate error while running sets the entry up again, and Home Assistant retries by itself until the controller answers.

## Changing the address

Settings → Devices & services → boneIO Black → the entry's menu → Reconfigure. Only the address is changed; no password is asked. If a different controller answers, nothing is changed.

## Areas

- A device's area set in Home Assistant is sent to its controller for outputs, groups, covers and inputs. The controller's own area and the devices reached over Modbus or CAN stay in Home Assistant.
- Clearing the area of an input's device, or deleting an area an input is in, is not sent: on the controller it would remove the input's own device for good. Such an area stays on the controller.
- A rename of an area goes both ways, to every controller that has that area.
- A change made while a controller is disconnected is sent when it is back. Nothing is reconciled at start.
- One switch per controller, in the entry's options, turns sending off. Areas changed on the controller still reach Home Assistant.

## Cleaning up

When the controller no longer reports some entities, Home Assistant offers a repair that lists them. It deletes only what it listed, after you confirm. Entities of Modbus and CAN devices are never listed. Deleting removes the entities' history.

## Diagnostics

Diagnostics hide the key and the certificate authority.

## License

See the license file.
