"""Bot messages written before chat_status.py: show what happened to their reports since."""

from construction_management.dpr_bot import chat_status, engine


def execute():
	if engine.ready():
		chat_status.refresh(live=False)
