"""Shared category groups, so every platform's own categories can be compared side by side."""

# Platform category name -> shared group. First matching rule wins (order matters).
RULES = [
    (("nut", "dates"), "Snacks, Sweets & Nuts"),
    (("baby", "kids"), "Baby"),
    (("pet",), "Pets"),
    (("pharma",), "Pharmacy"),
    (("clean", "laundry", "home", "household", "disposable", "tissue"), "Cleaning & Household"),
    (("beauty", "care", "perfume", "deodorant", "shave", "hair", "oral", "feminine", "skin",
      "make-up", "makeup", "moistur", "bath", "lash", "nail", "lens"), "Personal Care & Beauty"),
    (("fruit", "veg"), "Fruits & Vegetables"),
    (("meat", "poultry", "seafood", "chicken"), "Meat, Poultry & Seafood"),
    (("dairy", "cheese", "egg", "milk"), "Dairy, Eggs & Cheese"),
    (("bakery", "bread"), "Bakery"),
    (("deli", "ready to eat", "ready-to-eat", "ready to cook"), "Deli & Ready Meals"),
    (("ice cream", "frozen"), "Frozen & Ice Cream"),
    (("water", "beverage", "juice", "soft drink", "drink"), "Beverages & Water"),
    (("coffee", "tea"), "Coffee & Tea"),
    (("snack", "confection", "chocolate", "sweet", "candy", "candies"), "Snacks, Sweets & Nuts"),
    (("cook", "baking", "canned", "jarred", "rice", "pasta", "grain", "condiment", "sauce", "spice",
      "breakfast", "cereal", "spread"), "Pantry"),
    (("organic", "health", "protein", "diet"), "Health & Organic"),
]
GROUPS = ["Fruits & Vegetables", "Meat, Poultry & Seafood", "Dairy, Eggs & Cheese", "Bakery",
          "Deli & Ready Meals", "Frozen & Ice Cream", "Beverages & Water", "Coffee & Tea",
          "Snacks, Sweets & Nuts", "Pantry", "Health & Organic", "Baby", "Personal Care & Beauty",
          "Cleaning & Household", "Pets", "Pharmacy", "Other"]


def group_of(cat):
    c = cat.lower() if isinstance(cat, str) else ""
    for keys, g in RULES:
        if any(k in c for k in keys):
            return g
    return "Other"


PLATFORM_ORDER = ["Talabat Mart", "Circle", "Fiz", "Ninja"]
# Fixed colour per platform (validated categorical slots 1-4); a platform keeps its colour in every chart.
PLATFORM_COLORS = {"Talabat Mart": "#257de0", "Circle": "#f47230", "Fiz": "#00b894", "Ninja": "#f2a600"}
