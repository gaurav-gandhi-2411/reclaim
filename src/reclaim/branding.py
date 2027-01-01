from __future__ import annotations

# The single source for the product's user-visible name. The product is being renamed: new
# user-visible strings must take the name from here (or not contain it at all), never spell it
# out. The identifiers Windows knows the app by (task names, notification sender, links, exe) are
# derived from it in `identity.py`. Paths, the package name and names in the data folder are not.
# Another name alone makes a TEST build (own AppId, one test account). For a rename see `_REAL_NAME`
# in identity.py and the hashes in packaging/which_product.iss: installed copies keep their AppId.
PRODUCT_NAME = "Reclaim"

# What the user types in a terminal: the installed exe is named after the product, in lower case.
COMMAND_NAME = PRODUCT_NAME.lower()
