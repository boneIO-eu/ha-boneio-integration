"""Config flow for boneIO Black."""

from homeassistant.config_entries import ConfigFlow

from .const import DOMAIN


class BoneIOConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the setup of a boneIO Black controller."""

    VERSION = 1
