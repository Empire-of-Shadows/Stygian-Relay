from typing import Dict, Any

from storage.bot_specific.relay.forwarding.rule_schema import (
    CURRENT_RULE_SCHEMA_VERSION,
    MAX_MESSAGE_LENGTH,
)


class RuleSetupHelper:
    """A collection of static methods to assist with rule configuration."""

    @staticmethod
    async def create_initial_rule(source_channel_id: int,
                                  destination_channel_id: int,
                                  rule_name: str = None) -> Dict[str, Any]:
        """
        Creates a dictionary representing a new forwarding rule with default settings.

        Args:
            source_channel_id: The ID of the channel to watch for messages.
            destination_channel_id: The ID of the channel to forward messages to.
            rule_name: An optional custom name for the rule.

        Returns:
            A dictionary containing the complete default configuration for a new rule.
        """
        if not rule_name:
            rule_name = f"Forward from #{source_channel_id} to #{destination_channel_id}"

        # This dictionary represents the default state for any new rule.
        rule = {
            "schema_version": CURRENT_RULE_SCHEMA_VERSION,
            "name": rule_name,
            "source_channel_id": source_channel_id,
            "destination_channel_id": destination_channel_id,
            "is_active": True,
            "message_types": {
                "text": True,
                "media": True,
                "links": True,
                "embeds": True,
                "files": True,
                "stickers": False
            },
            "filters": {
                "require_keywords": [],
                "block_keywords": [],
                "min_length": 0,
                "max_length": MAX_MESSAGE_LENGTH
            },
            "formatting": {
                "include_author": True,
                "add_prefix": "",
                "add_suffix": "",
                "forward_attachments": True,
                "forward_embeds": True,
                "forward_style": "native"
            },
            "advanced_options": {
                "case_sensitive": False,
                "whole_word_only": False
            }
        }
        return rule


# Make the helper class available for import.
rule_setup_helper = RuleSetupHelper()