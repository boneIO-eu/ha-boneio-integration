# Changelog

0.4.0 is the first published release; the earlier versions were used only in development.

## Unreleased

- An issue in Repairs while a controller's supply voltage is too low for its relays, or while the controller overheats. It names the controller, says what to do and goes by itself.

## 0.7.0

- Home Assistant's areas are sent to the controller, by name, after every connection and whenever an area is added, renamed or removed. The controller's panel offers the ones it does not have for import, in Settings → Areas and in the area list of a device's form; nothing is added on the controller until someone picks it there. It needs a controller that takes the list (an older one is sent nothing) and a key allowed to set areas; with "send areas to the controller" turned off in the entry's options, the list is not sent either.
- Events have names in Home Assistant's history and automation editor, in English and Polish: a press, a double, triple or long press, the press sequences (double then long, single then long, double then single), and the irrigation and security events. Until now the raw type showed, such as `double_then_long`.
- An alarm panel offers no arming and no trigger while the key lacks the controller's alarm permission, and offers them again as soon as it is given back, without a reload. Disarm cannot be hidden in Home Assistant: its button stays and is refused like the rest.
- A new icon: the boneIO "b" on a blue tile; the boneIO wordmark is the logo, in light and dark versions.
- Requires `aioboneio` 0.4.0.

## 0.6.0

- A name given in Home Assistant to a controller's device, or to the device's main entity, is sent to the controller, which keeps it and sends it back. Home Assistant's own override is then cleared, so the controller's name is the only one. It needs a controller that allows names from Home Assistant (a setting in its panel, off by default); when the controller refuses, or does not allow it, the name stays set in Home Assistant only, as before. Setting the default name again sends nothing. Other entities keep their names local to Home Assistant.
- An area, or the rename of an area, is not sent to a controller that does not allow it (settings in its panel); Home Assistant keeps its value, and it is logged once. Until now the controller refused it and the area was put back.
- Requires `aioboneio` 0.3.0.

## 0.5.0

- A controller is added with a one-time pairing code from its panel (Settings → Home Assistant → "Pair Home Assistant"), instead of the administrator's password and a comparison of codes by eye. The code proves the controller to Home Assistant and Home Assistant to the controller, so a controller with a swapped certificate authority cannot make a key. It needs a controller application with pairing codes (1.7 builds); an older one is told to update.
- Re-authentication takes the same code, which also vouches for a new certificate authority. Changing the address asks for a code only when the controller at the new address has another authority.
- Requires `aioboneio` 0.2.0.

## 0.4.0

- The logbook says what switched an entity: the wall button, the schedule, the timer, the web panel, an MQTT command, an interlock or an MCP tool. It needs a controller application that sends causes (1.7 builds with this feature); with an older one nothing changes.
- The Marketplace files: the repository can be added to Home Assistant's Marketplace and is checked by the catalogue's validation.
- A logo for the light and the dark theme.
- The readme says how to install through the Marketplace and how to leave out the cause events in the recorder; it also corrects what deleting entities does to their history.

## 0.3.0

- Areas are reconciled after every connection from a remembered state, so a change made on one side while the other was away (a lost connection, a restart) is carried over once they are connected again. If both sides changed the same thing, the value in Home Assistant is kept.

## 0.2.0

- Areas go both ways: the area of a device and the rename of an area made in Home Assistant are sent to the controller, and a rename on the controller comes back.
- Re-authentication when the key is revoked or the controller's certificate changes, with the old and the new comparison code.
- Reconfiguring the controller's address from the entry's menu, and diagnostics that list the devices whose areas differ.
- A repair that lists the entities the controller no longer has and deletes them after you confirm; an entity the controller moves to another device follows it.

## 0.1.0

- Adding a controller by its address or from discovery, paired with a comparison code and an administrator's password used once to make an API key.
- The controller's devices and entities in Home Assistant: switch, light, cover, valve, binary sensor, sensor, number, select, button, event, update, climate, water heater and alarm control panel.
- Entities and devices added, changed or removed on the controller follow at run time; the connection comes back by itself.
