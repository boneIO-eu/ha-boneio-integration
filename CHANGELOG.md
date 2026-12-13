# Changelog

0.4.0 is the first published release; the earlier versions were used only in development.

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
