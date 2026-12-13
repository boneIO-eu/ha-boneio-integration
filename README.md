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

1. Home Assistant shows a comparison code. Open the controller's panel, go to Settings → Home Assistant and check that it shows exactly the same code. Continue only if it does.
2. Enter the user name and password of an administrator of the controller. They are used once to make an API key and are not stored.
3. The controller is added.

If you installed your own certificate on the controller, there is no code to compare: enter the name from the certificate as the address, and the controller is added under that name.

Each controller is its own entry. When one is added and others have been discovered, Home Assistant offers the next one right away.

## What appears

- One device per controller, the devices reached through it (Modbus, CAN input module) and a device for each output, input and so on.
- When a device is first added, its area is taken from the controller.
- Platforms in this version: switch, light, cover, valve, binary sensor, sensor, number, button, event and update.
- Not supported yet: select, climate, water heater and alarm control panel.

## MQTT discovery

If MQTT discovery and this integration are both active for the same controller, every entity appears twice. Use one of the two.

## Keys

The API key lasts a year and is renewed by the integration on its own.

- If the key is revoked on the controller, remove the entry in Home Assistant and add the controller again.
- If you remove an entry in Home Assistant, revoke its key in the controller's panel (Settings → Home Assistant); the integration cannot do it.
- If adding fails after the key was made, Home Assistant says so and names the key to remove in the controller's panel.

## License

See the license file.
