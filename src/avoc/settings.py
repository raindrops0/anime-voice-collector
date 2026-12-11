"""Model choices shared by processing and labeling."""

DEFAULT_MODELS = ("anime-va", "anime-char", "redimnet2-b6")
"""The three voiceprints work best together."""

FRONTIER_MODELS = ("anime-va", "kyaraembed", "redimnet2-plus")
"""Next-generation 3-model ensemble benchmarked on workspace-mushoku.
Kept separate from DEFAULT_MODELS so existing workspaces load without recomputing caches."""

GROUPING_MODEL = "anime-va"
"""The Groups view uses only this one model. Its threshold of 0.70 was measured. The joined
voiceprint was not measured."""
