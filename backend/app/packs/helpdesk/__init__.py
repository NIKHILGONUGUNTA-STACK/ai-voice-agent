"""Helpdesk vertical pack auto-registration."""

from app.packs.helpdesk.pack import HELPDESK_PACK, HelpdeskConnector, register_helpdesk_pack

register_helpdesk_pack()

__all__ = ["HELPDESK_PACK", "HelpdeskConnector", "register_helpdesk_pack"]
