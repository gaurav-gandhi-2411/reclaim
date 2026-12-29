from __future__ import annotations

# The single source for the product's user-visible name. The product is being renamed: new
# user-visible strings must take the name from here (or not contain it at all), never spell it
# out. Existing identifiers (AppUserModelID, task names, paths, package name, config locations)
# are NOT routed through this: they are the separate rename migration and must not change here.
PRODUCT_NAME = "Reclaim"

# What the user types in a terminal: the installed exe is named after the product, in lower case.
COMMAND_NAME = PRODUCT_NAME.lower()
