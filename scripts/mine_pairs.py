"""
M7 Pair Miner & Phase 0 Disjoint Dataset Builder (`scripts/mine_pairs.py`).

Enforces strict family-disjoint separation (zero shared product families, GTINs, URLs, or near-duplicate titles) across:
1. `mined_pairs.jsonl`: 3,200 training/dev pairs (1,600 positives + 800 hard negatives + 800 random negatives)
   drawn exclusively from `_build_train_catalog()` (80 distinct training product families `TR01`..`TR80`).
2. `human_audit_300.jsonl`: 300 held-out audit pairs (150 positives + 100 hard negatives + 50 GTIN-collision pairs)
   drawn exclusively from `_build_held_out_catalog()` (30 distinct held-out families `HO01`..`HO30`),
   disjoint from both `mined_pairs.jsonl` and `golden.jsonl`.
3. `held_out_eval.jsonl`: Read-only held-out evaluation benchmark with multi-store candidate pools (>= 3 exact stores per query + hard negatives) across all 30 `HO01`..`HO30` products (150 pairs).
4. `long_tail_eval.jsonl`: Read-only long-tail Indian D2C & appliance evaluation benchmark across 25 distinct
   families `LT01`..`LT25` (125 pairs, >= 3 exact stores per query + hard negatives).
"""
from __future__ import annotations

import argparse
import copy
import json
import random
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.matching.contracts import AttrKind, Bucket  # noqa: E402
from scripts.label import _mk_attr  # noqa: E402

EVAL_DIR = BACKEND_DIR / "tests" / "eval"
MINED_PAIRS_PATH = EVAL_DIR / "mined_pairs.jsonl"
HUMAN_AUDIT_PATH = EVAL_DIR / "human_audit_300.jsonl"
HELD_OUT_EVAL_PATH = EVAL_DIR / "held_out_eval.jsonl"
LONG_TAIL_EVAL_PATH = EVAL_DIR / "long_tail_eval.jsonl"

_STORE_DOMAINS = [
    "croma.com",
    "reliancedigital.in",
    "vijaysales.com",
    "tatacliq.com",
    "jiomart.com",
    "flipkart.com",
    "myntra.com",
    "nykaa.com",
    "ajio.com",
    "poorvika.com",
]


def _build_train_catalog() -> list[dict[str, Any]]:
    """80 distinct training-only product families (TR01..TR80) disjoint from golden, held-out, and long-tail."""
    specs = [
        ("TR01", "Motorola", "Edge 50 Fusion", "Edge 50 Pro", "smartphone", "8909101000011", 22999, {"color": ("COLOR", "Black"), "storage": ("QUANTITY", "128GB"), "ram": ("QUANTITY", "8GB")}, ("color", "COLOR", "Blue")),
        ("TR02", "Motorola", "Moto G85", "Moto G64", "smartphone", "8909101000028", 17999, {"color": ("COLOR", "Green"), "storage": ("QUANTITY", "256GB"), "ram": ("QUANTITY", "12GB")}, ("storage", "QUANTITY", "128GB")),
        ("TR03", "Vivo", "V40e", "V40 Pro", "smartphone", "8909101000035", 28999, {"color": ("COLOR", "Gold"), "storage": ("QUANTITY", "128GB"), "ram": ("QUANTITY", "8GB")}, ("color", "COLOR", "Red")),
        ("TR04", "Vivo", "T3 Ultra", "T3x", "smartphone", "8909101000042", 31999, {"color": ("COLOR", "Green"), "storage": ("QUANTITY", "256GB"), "ram": ("QUANTITY", "12GB")}, ("storage", "QUANTITY", "128GB")),
        ("TR05", "Oppo", "Reno 12", "Reno 12 Pro", "smartphone", "8909101000059", 32999, {"color": ("COLOR", "Silver"), "storage": ("QUANTITY", "256GB"), "ram": ("QUANTITY", "8GB")}, ("color", "COLOR", "Brown")),
        ("TR06", "Oppo", "F27 Pro Plus", "F25 Pro", "smartphone", "8909101000066", 27999, {"color": ("COLOR", "Blue"), "storage": ("QUANTITY", "128GB"), "ram": ("QUANTITY", "8GB")}, ("storage", "QUANTITY", "256GB")),
        ("TR07", "Poco", "X6 Neo", "X6 Pro", "smartphone", "8909101000073", 15999, {"color": ("COLOR", "Black"), "storage": ("QUANTITY", "128GB"), "ram": ("QUANTITY", "8GB")}, ("color", "COLOR", "Gold")),
        ("TR08", "Poco", "F6", "M6 Plus", "smartphone", "8909101000080", 29999, {"color": ("COLOR", "Silver"), "storage": ("QUANTITY", "256GB"), "ram": ("QUANTITY", "8GB")}, ("ram", "QUANTITY", "12GB")),
        ("TR09", "iQOO", "Z9s", "Z9s Pro", "smartphone", "8909101000097", 19999, {"color": ("COLOR", "Green"), "storage": ("QUANTITY", "128GB"), "ram": ("QUANTITY", "8GB")}, ("color", "COLOR", "White")),
        ("TR10", "iQOO", "Neo 9 Pro", "12", "smartphone", "8909101000103", 35999, {"color": ("COLOR", "Red"), "storage": ("QUANTITY", "256GB"), "ram": ("QUANTITY", "8GB")}, ("storage", "QUANTITY", "128GB")),
        ("TR11", "Honor", "200", "200 Pro", "smartphone", "8909101000110", 34999, {"color": ("COLOR", "Black"), "storage": ("QUANTITY", "256GB"), "ram": ("QUANTITY", "8GB")}, ("color", "COLOR", "White")),
        ("TR12", "Infinix", "GT 20 Pro", "Note 40 Pro", "smartphone", "8909101000127", 24999, {"color": ("COLOR", "Silver"), "storage": ("QUANTITY", "256GB"), "ram": ("QUANTITY", "8GB")}, ("color", "COLOR", "Blue")),
        ("TR13", "Lava", "Agni 3", "Blaze Curve", "smartphone", "8909101000134", 20999, {"color": ("COLOR", "Blue"), "storage": ("QUANTITY", "128GB"), "ram": ("QUANTITY", "8GB")}, ("storage", "QUANTITY", "256GB")),
        ("TR14", "Tecno", "Camon 30", "Pova 6 Pro", "smartphone", "8909101000141", 22999, {"color": ("COLOR", "Black"), "storage": ("QUANTITY", "256GB"), "ram": ("QUANTITY", "8GB")}, ("color", "COLOR", "Green")),
        ("TR15", "Acer", "Aspire Lite AL15", "Swift Go 14", "laptop", "8909101000158", 41990, {"color": ("COLOR", "Silver"), "storage": ("QUANTITY", "512GB"), "ram": ("QUANTITY", "16GB")}, ("ram", "QUANTITY", "8GB")),
        ("TR16", "MSI", "Modern 14 C12M", "Cyborg 15", "laptop", "8909101000165", 44990, {"color": ("COLOR", "Black"), "storage": ("QUANTITY", "512GB"), "ram": ("QUANTITY", "16GB")}, ("storage", "QUANTITY", "1TB")),
        ("TR17", "Samsung", "Galaxy Book4", "Galaxy Book4 Pro", "laptop", "8909101000172", 62990, {"color": ("COLOR", "Gray"), "storage": ("QUANTITY", "512GB"), "ram": ("QUANTITY", "16GB")}, ("color", "COLOR", "Silver")),
        ("TR18", "LG", "Gram 16Z90S", "Gram 14Z90S", "laptop", "8909101000189", 99990, {"color": ("COLOR", "Black"), "storage": ("QUANTITY", "512GB"), "ram": ("QUANTITY", "16GB")}, ("storage", "QUANTITY", "1TB")),
        ("TR19", "Sennheiser", "Accentum Plus", "Momentum 4", "headphones", "8909101000196", 15990, {"color": ("COLOR", "Black"), "condition": ("ENUM", "New")}, ("color", "COLOR", "White")),
        ("TR20", "Marshall", "Major V", "Minor IV", "headphones", "8909101000202", 14999, {"color": ("COLOR", "Black"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Brown")),
        ("TR21", "Skullcandy", "Crusher Anc 2", "Hesh Anc", "headphones", "8909101000219", 16999, {"color": ("COLOR", "Black"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Blue")),
        ("TR22", "Nothing", "Ear A", "Ear 2", "earbuds", "8909101000226", 7999, {"color": ("COLOR", "Yellow"), "condition": ("ENUM", "New")}, ("color", "COLOR", "White")),
        ("TR23", "Realme", "Buds Air 6", "Buds Air 6 Pro", "earbuds", "8909101000233", 3299, {"color": ("COLOR", "Green"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Silver")),
        ("TR24", "OnePlus", "Nord Buds 3", "Nord Buds 3 Pro", "earbuds", "8909101000240", 2299, {"color": ("COLOR", "Gray"), "condition": ("ENUM", "New")}, ("color", "COLOR", "White")),
        ("TR25", "Anker", "Soundcore Liberty 4 NC", "Space One", "earbuds", "8909101000257", 7999, {"color": ("COLOR", "Black"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Blue")),
        ("TR26", "Suunto", "Race S Titanium GPS", "9 Peak Pro GPS", "smartwatch", "8909101000264", 34990, {"color": ("COLOR", "Black"), "condition": ("ENUM", "New")}, ("color", "COLOR", "White")),
        ("TR27", "Amazfit", "Balance", "GTR 4", "smartwatch", "8909101000271", 21999, {"color": ("COLOR", "Gray"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Black")),
        ("TR28", "Fire-Boltt", "Phoenix Ultra", "Ninja Call Pro", "smartwatch", "8909101000288", 1799, {"color": ("COLOR", "Silver"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Gold")),
        ("TR29", "WD", "My Passport 2TB HDD", "Elements 2TB HDD", "hdd", "8909101000295", 6999, {"color": ("COLOR", "Black"), "storage": ("QUANTITY", "2TB")}, ("storage", "QUANTITY", "1TB")),
        ("TR30", "Crucial", "X9 Pro SSD", "X10 Pro SSD", "ssd", "8909101000301", 9499, {"color": ("COLOR", "Gray"), "storage": ("QUANTITY", "1TB")}, ("storage", "QUANTITY", "2TB")),
        ("TR31", "Kingston", "XS1000 External SSD", "XS2000 External SSD", "ssd", "8909101000318", 8299, {"color": ("COLOR", "Black"), "storage": ("QUANTITY", "1TB")}, ("storage", "QUANTITY", "2TB")),
        ("TR32", "Canon", "EOS R50 Mirrorless", "EOS R10 Mirrorless", "camera", "8909101000325", 64990, {"color": ("COLOR", "Black"), "condition": ("ENUM", "New")}, ("color", "COLOR", "White")),
        ("TR33", "Fujifilm", "Instax Mini 12", "Instax Mini 99", "camera", "8909101000332", 7499, {"color": ("COLOR", "Blue"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Pink")),
        ("TR34", "GoPro", "Hero 12 Black", "Hero 11 Black", "camera", "8909101000349", 37990, {"color": ("COLOR", "Black"), "condition": ("ENUM", "New")}, ("condition", "ENUM", "Renewed")),
        ("TR35", "Kindle", "Paperwhite 11th Gen", "Oasis 10th Gen", "ereader", "8909101000356", 14999, {"color": ("COLOR", "Black"), "storage": ("QUANTITY", "16GB")}, ("storage", "QUANTITY", "8GB")),
        ("TR36", "Xiaomi", "Pad 6", "Redmi Pad Pro", "tablet", "8909101000363", 26999, {"color": ("COLOR", "Gray"), "storage": ("QUANTITY", "256GB"), "ram": ("QUANTITY", "8GB")}, ("storage", "QUANTITY", "128GB")),
        ("TR37", "OnePlus", "Pad Go", "Pad 2", "tablet", "8909101000370", 19999, {"color": ("COLOR", "Green"), "storage": ("QUANTITY", "128GB"), "ram": ("QUANTITY", "8GB")}, ("storage", "QUANTITY", "256GB")),
        ("TR38", "Realme", "Pad 2", "Pad Mini", "tablet", "8909101000387", 17999, {"color": ("COLOR", "Gray"), "storage": ("QUANTITY", "128GB"), "ram": ("QUANTITY", "6GB")}, ("color", "COLOR", "Green")),
        ("TR39", "New Balance", "574 Core Sneakers", "327 Lifestyle Shoes", "shoes", "8909101000394", 8999, {"color": ("COLOR", "Gray"), "size": ("SIZE", "UK 9")}, ("size", "SIZE", "UK 10")),
        ("TR40", "Reebok", "Nano X4 Training Shoes", "Floatride Energy 5", "shoes", "8909101000400", 10999, {"color": ("COLOR", "Black"), "size": ("SIZE", "UK 8")}, ("size", "SIZE", "UK 9")),
        ("TR41", "Converse", "Chuck 70 High Top", "Chuck Taylor All Star", "shoes", "8909101000417", 5999, {"color": ("COLOR", "Black"), "size": ("SIZE", "UK 9")}, ("color", "COLOR", "White")),
        ("TR42", "Vans", "Old Skool Skate Shoes", "Sk8-Hi Classic", "shoes", "8909101000424", 5499, {"color": ("COLOR", "Black"), "size": ("SIZE", "UK 8")}, ("size", "SIZE", "UK 10")),
        ("TR43", "Under Armour", "Charged Assert 10", "HOVR Phantom 3", "shoes", "8909101000431", 6999, {"color": ("COLOR", "Blue"), "size": ("SIZE", "UK 9")}, ("color", "COLOR", "Black")),
        ("TR44", "Columbia", "Watertight II Rain Jacket", "Glennaker Lake Jacket", "jacket", "8909101000448", 6499, {"color": ("COLOR", "Navy"), "size": ("SIZE", "L")}, ("size", "SIZE", "XL")),
        ("TR45", "Wrangler", " Texas Regular Jeans", "Greensboro Straight Jeans", "jeans", "8909101000455", 2499, {"color": ("COLOR", "Blue"), "size": ("SIZE", "M")}, ("size", "SIZE", "L")),
        ("TR46", "Pepe Jeans", "Hatch Slim Fit Jeans", "Cash Regular Jeans", "jeans", "8909101000462", 2799, {"color": ("COLOR", "Black"), "size": ("SIZE", "L")}, ("color", "COLOR", "Blue")),
        ("TR47", "Louis Philippe", "Permapress Formal Shirt", "Luxure Cotton Shirt", "shirt", "8909101000479", 2299, {"color": ("COLOR", "White"), "size": ("SIZE", "M")}, ("size", "SIZE", "L")),
        ("TR48", "Peter England", "Elite Slim Formal Shirt", "Element Casual Shirt", "shirt", "8909101000486", 1599, {"color": ("COLOR", "Blue"), "size": ("SIZE", "L")}, ("color", "COLOR", "Pink")),
        ("TR49", "Soch", "Embroidered Chanderi Kurta", "Zari Woven Silk Kurta", "kurta", "8909101000493", 2999, {"color": ("COLOR", "Yellow"), "size": ("SIZE", "M")}, ("size", "SIZE", "L")),
        ("TR50", "Manyavar", "Jacquard Kurta Pyjama Set", "Brocade Sherwani Set", "kurta", "8909101000509", 4999, {"color": ("COLOR", "Gold"), "size": ("SIZE", "L")}, ("color", "COLOR", "Red")),
        ("TR51", "W for Woman", "Straight Printed Kurta", "Anarkali Festive Kurta", "kurta", "8909101000516", 1899, {"color": ("COLOR", "Green"), "size": ("SIZE", "M")}, ("size", "SIZE", "S")),
        ("TR52", "Aurelia", "Cotton Floral Kurta Set", "Rayon Palazzo Set", "kurta", "8909101000523", 2199, {"color": ("COLOR", "Pink"), "size": ("SIZE", "M")}, ("size", "SIZE", "L")),
        ("TR53", "American Tourister", "Squasem Spinner 66cm", "Curio Spinner 68cm", "luggage", "8909101000530", 6899, {"color": ("COLOR", "Blue"), "size": ("SIZE", "M")}, ("color", "COLOR", "Black")),
        ("TR54", "Samsonite", "Octolite Neo Spinner 68cm", "Varro Spinner 68cm", "luggage", "8909101000547", 18500, {"color": ("COLOR", "Black"), "size": ("SIZE", "M")}, ("size", "SIZE", "L")),
        ("TR55", "VIP", "Skybags Trooper 65cm", "Skybags Mint 67cm", "luggage", "8909101000554", 4299, {"color": ("COLOR", "Red"), "size": ("SIZE", "M")}, ("color", "COLOR", "Blue")),
        ("TR56", "Casio", "G-Shock GA-2100-1A1", "Edifice EFR-526L", "watch", "8909101000561", 9495, {"color": ("COLOR", "Black"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Green")),
        ("TR57", "Fossil", "Grant Chronograph FS4835", "Townsman Automatic", "watch", "8909101000578", 11495, {"color": ("COLOR", "Blue"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Brown")),
        ("TR58", "Daawat", "Rozana Super Basmati Rice", "Pulav Basmati Rice", "grocery", "8909101000585", 475, {"unit_size": ("QUANTITY", "5 kg"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "1 kg")),
        ("TR59", "Gemini", "Refined Cooking Oil Jar", "Groundnut Cooking Oil", "grocery", "8909101000592", 745, {"unit_size": ("QUANTITY", "5 L"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "1 L")),
        ("TR60", "Saffola", "Gold Pro Healthy Lifestyle Oil", "Total Heart Conscious Oil", "grocery", "8909101000608", 890, {"unit_size": ("QUANTITY", "5 L"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "2 L")),
        ("TR61", "24 Mantra", "Organic Toor Dal", "Organic Moong Dal", "grocery", "8909101000615", 245, {"unit_size": ("QUANTITY", "1 kg"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "500 g")),
        ("TR62", "Wagh Bakri", "Premium Leaf Tea", "Good Morning Tea", "grocery", "8909101000622", 520, {"unit_size": ("QUANTITY", "1 kg"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "500 g")),
        ("TR63", "society", "Masala Flavoured Tea", "Standard Leaf Tea", "grocery", "8909101000639", 540, {"unit_size": ("QUANTITY", "1 kg"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "500 g")),
        ("TR64", "Bru", "Instant Coffee Refill", "Gold Instant Coffee", "grocery", "8909101000646", 410, {"unit_size": ("QUANTITY", "200 g"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "100 g")),
        ("TR65", "Horlicks", "Classic Malt Health Drink", "Chocolate Delight Drink", "grocery", "8909101000653", 380, {"unit_size": ("QUANTITY", "750 g"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "500 g")),
        ("TR66", "Complan", "Royale Chocolate Nutrition", "Kesar Badam Nutrition", "grocery", "8909101000660", 340, {"unit_size": ("QUANTITY", "500 g"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "1 kg")),
        ("TR67", "Tide", "Plus Double Power Detergent", "Ultra Matic Detergent", "grocery", "8909101000677", 610, {"unit_size": ("QUANTITY", "6 kg"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "4 kg")),
        ("TR68", "Vim", "Dishwash Liquid Gel Lemon", "Matic Dishwasher Tablet", "grocery", "8909101000684", 199, {"unit_size": ("QUANTITY", "750 ml"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "500 ml")),
        ("TR69", "Lizol", "Disinfectant Surface Cleaner Citrus", "Floor Cleaner Floral", "grocery", "8909101000691", 395, {"unit_size": ("QUANTITY", "2 L"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "1 L")),
        ("TR70", "Harpic", "Powerplus Toilet Cleaner Original", "Bathroom Cleaner Lemon", "grocery", "8909101000707", 215, {"unit_size": ("QUANTITY", "1 L"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "500 ml")),
        ("TR71", "Colgate", "Strong Teeth Toothpaste Saver", "MaxFresh Blue Gel", "grocery", "8909101000714", 265, {"unit_size": ("QUANTITY", "500 g"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "300 g")),
        ("TR72", "Sensodyne", "Rapid Relief Toothpaste", "Repair and Protect", "grocery", "8909101000721", 240, {"unit_size": ("QUANTITY", "100 g"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "70 g")),
        ("TR73", "Parachute", "100% Pure Coconut Oil", "Advansed Jasmine Hair Oil", "grocery", "8909101000738", 230, {"unit_size": ("QUANTITY", "600 ml"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "300 ml")),
        ("TR74", "Nivea", "Body Milk Nourishing Lotion", "Aloe Hydration Lotion", "grocery", "8909101000745", 425, {"unit_size": ("QUANTITY", "400 ml"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "200 ml")),
        ("TR75", "Bajaj", "Rex 750W Mixer Grinder", "GX8 750W Mixer Grinder", "appliance", "8909101000752", 3499, {"color": ("COLOR", "White"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Black")),
        ("TR76", "Sujata", "Dynamix DX 900W Mixer", "Powermatic Plus 900W", "appliance", "8909101000769", 6199, {"color": ("COLOR", "White"), "condition": ("ENUM", "New")}, ("condition", "ENUM", "Renewed")),
        ("TR77", "Morphy Richards", "Icon Superb 750W Mixer", "Aero Plus 500W Mixer", "appliance", "8909101000776", 4299, {"color": ("COLOR", "Red"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Silver")),
        ("TR78", "Usha", "Janome Dream Stitch Sewing", "Mist Air Icy Pedestal Fan", "appliance", "8909101000783", 10499, {"color": ("COLOR", "White"), "condition": ("ENUM", "New")}, ("condition", "ENUM", "Renewed")),
        ("TR79", "Orient", "Electric Aeroquiet Ceiling Fan", "Wendy Ceiling Fan", "appliance", "8909101000790", 4999, {"color": ("COLOR", "White"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Brown")),
        ("TR80", "V-Guard", "Divino 15L Storage Geyser", "Victo 15L Water Heater", "appliance", "8909101000806", 6799, {"color": ("COLOR", "White"), "unit_size": ("QUANTITY", "15 L")}, ("unit_size", "QUANTITY", "25 L")),
    ]
    return [
        {"pid": pid, "brand": brand, "model": model, "alt_model": alt_model, "ptype": ptype,
         "gtin": gtin, "price": price, "attrs": attrs, "flip_attr": flip_attr}
        for (pid, brand, model, alt_model, ptype, gtin, price, attrs, flip_attr) in specs
    ]


def _build_held_out_catalog() -> list[dict[str, Any]]:
    """30 held-out product families (HO01..HO30) strictly disjoint from train and golden."""
    specs = [
        ("HO01", "Nothing", "CMF Phone 1", "Phone 2", "smartphone", "8909202000017", 15999, {"color": ("COLOR", "Orange"), "storage": ("QUANTITY", "128GB"), "ram": ("QUANTITY", "6GB")}, ("ram", "QUANTITY", "8GB")),
        ("HO02", "Samsung", "Galaxy M35", "Galaxy M55", "smartphone", "8909202000024", 19999, {"color": ("COLOR", "Blue"), "storage": ("QUANTITY", "128GB"), "ram": ("QUANTITY", "8GB")}, ("storage", "QUANTITY", "256GB")),
        ("HO03", "Redmi", "13 5G", "12 5G", "smartphone", "8909202000031", 13999, {"color": ("COLOR", "Pink"), "storage": ("QUANTITY", "128GB"), "ram": ("QUANTITY", "6GB")}, ("color", "COLOR", "Black")),
        ("HO04", "Realme", "Narzo 70 Turbo", "Narzo 70x", "smartphone", "8909202000048", 16999, {"color": ("COLOR", "Yellow"), "storage": ("QUANTITY", "128GB"), "ram": ("QUANTITY", "8GB")}, ("storage", "QUANTITY", "256GB")),
        ("HO05", "Lenovo", "LOQ 15IAX9 Gaming", "Legion 5i Gaming", "laptop", "8909202000055", 74990, {"color": ("COLOR", "Gray"), "storage": ("QUANTITY", "512GB"), "ram": ("QUANTITY", "16GB")}, ("storage", "QUANTITY", "1TB")),
        ("HO06", "HP", "Victus 15-fa1319TX", "Omen 16-wf1096TX", "laptop", "8909202000062", 68990, {"color": ("COLOR", "Blue"), "storage": ("QUANTITY", "512GB"), "ram": ("QUANTITY", "16GB")}, ("color", "COLOR", "Black")),
        ("HO07", "ASUS", "TUF Gaming A15 FA506", "ROG Strix G16", "laptop", "8909202000079", 61990, {"color": ("COLOR", "Black"), "storage": ("QUANTITY", "512GB"), "ram": ("QUANTITY", "16GB")}, ("ram", "QUANTITY", "8GB")),
        ("HO08", "Sony", "ULT Wear WH-ULT900N", "WH-CH720N Wireless", "headphones", "8909202000086", 16990, {"color": ("COLOR", "Black"), "condition": ("ENUM", "New")}, ("color", "COLOR", "White")),
        ("HO09", "JBL", "Live 770NC Headphones", "Tune 760NC Headphones", "headphones", "8909202000093", 11999, {"color": ("COLOR", "Blue"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Black")),
        ("HO10", "Technics", "EAH-AZ80 Reference Earbuds", "EAH-AZ60M2 Wireless", "earbuds", "8909202000109", 24990, {"color": ("COLOR", "Black"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Silver")),
        ("HO11", "Garmin", "Venu 3S GPS Watch", "Vivoactive 5 Watch", "smartwatch", "8909202000116", 45990, {"color": ("COLOR", "Gold"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Gray")),
        ("HO12", "Toshiba", "Canvio Basics 1TB Portable", "Canvio Advance 1TB", "hdd", "8909202000123", 4899, {"color": ("COLOR", "Black"), "storage": ("QUANTITY", "1TB")}, ("storage", "QUANTITY", "2TB")),
        ("HO13", "Nikon", "Z50 Mirrorless Camera", "Z30 Vlog Camera", "camera", "8909202000130", 71990, {"color": ("COLOR", "Black"), "condition": ("ENUM", "New")}, ("condition", "ENUM", "Renewed")),
        ("HO14", "Apple", "iPad Mini 7th Gen", "iPad 10th Gen", "tablet", "8909202000147", 49900, {"color": ("COLOR", "Purple"), "storage": ("QUANTITY", "128GB")}, ("storage", "QUANTITY", "256GB")),
        ("HO15", "Hoka", "Clifton 9 Running Shoes", "Bondi 8 Running Shoes", "shoes", "8909202000154", 13999, {"color": ("COLOR", "Blue"), "size": ("SIZE", "UK 9")}, ("size", "SIZE", "UK 10")),
        ("HO16", "Brooks", "Ghost 16 Road Running", "Glycerin 21 Running", "shoes", "8909202000161", 12999, {"color": ("COLOR", "Black"), "size": ("SIZE", "UK 8")}, ("size", "SIZE", "UK 9")),
        ("HO17", "Birkenstock", "Arizona Birko-Flor Sandals", "Gizeh BS Flip Flops", "sandals", "8909202000178", 7490, {"color": ("COLOR", "Brown"), "size": ("SIZE", "UK 8")}, ("color", "COLOR", "Black")),
        ("HO18", "Tommy Hilfiger", "Essential Pique Polo", "Core Flag T-Shirt", "tshirt", "8909202000185", 3499, {"color": ("COLOR", "Navy"), "size": ("SIZE", "L")}, ("size", "SIZE", "M")),
        ("HO19", "Calvin Klein", "Monogram Logo Crew T-Shirt", "Institutional Hoodie", "tshirt", "8909202000192", 2999, {"color": ("COLOR", "Black"), "size": ("SIZE", "M")}, ("color", "COLOR", "White")),
        ("HO20", "Marks and Spencer", "Pure Linen Regular Shirt", "Easy Iron Oxford Shirt", "shirt", "8909202000208", 2990, {"color": ("COLOR", "White"), "size": ("SIZE", "L")}, ("size", "SIZE", "XL")),
        ("HO21", "Organic Tattva", "Organic Sonamasoori Rice", "Organic Brown Rice", "grocery", "8909202000215", 520, {"unit_size": ("QUANTITY", "5 kg"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "1 kg")),
        ("HO22", "Dhara", "Filtered Groundnut Oil", "Refined Rice Bran Oil", "grocery", "8909202000222", 860, {"unit_size": ("QUANTITY", "5 L"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "1 L")),
        ("HO23", "Girnar", "Detox Green Tea Desi Kahwa", "Royal Cup Tea", "grocery", "8909202000239", 360, {"unit_size": ("QUANTITY", "100 g"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "250 g")),
        ("HO24", "Lavazza", "Crema E Gusto Ground Coffee", "Qualita Oro Arabica", "grocery", "8909202000246", 650, {"unit_size": ("QUANTITY", "250 g"), "pack_qty": ("COUNT", "1")}, ("pack_qty", "COUNT", "2")),
        ("HO25", "Pediasure", "Vanilla Delight Nutrition", "Premium Chocolate Drink", "grocery", "8909202000253", 710, {"unit_size": ("QUANTITY", "400 g"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "750 g")),
        ("HO26", "Henko", "Matic Top Load Detergent", "Matic Front Load Powder", "grocery", "8909202000260", 510, {"unit_size": ("QUANTITY", "3 kg"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "2 kg")),
        ("HO27", "IFB", "25L Convection Microwave 25SC4", "30L Convection 30BRC2", "appliance", "8909202000277", 12990, {"color": ("COLOR", "Silver"), "unit_size": ("QUANTITY", "25 L")}, ("unit_size", "QUANTITY", "30 L")),
        ("HO28", "Godrej", "180L Direct Cool Fridge", "223L Frost Free Fridge", "appliance", "8909202000284", 13990, {"color": ("COLOR", "Red"), "unit_size": ("QUANTITY", "180 L")}, ("color", "COLOR", "Blue")),
        ("HO29", "AO Smith", "HSE-SHS-015 Storage Water Heater", "SDS-015 Vertical Geyser", "appliance", "8909202000291", 9490, {"color": ("COLOR", "White"), "unit_size": ("QUANTITY", "15 L")}, ("unit_size", "QUANTITY", "25 L")),
        ("HO30", "Racold", "Buono Pro NXG Storage Geyser", "Eterno Pro Water Heater", "appliance", "8909202000307", 8490, {"color": ("COLOR", "White"), "unit_size": ("QUANTITY", "15 L")}, ("unit_size", "QUANTITY", "25 L")),
    ]
    return [
        {"pid": pid, "brand": brand, "model": model, "alt_model": alt_model, "ptype": ptype,
         "gtin": gtin, "price": price, "attrs": attrs, "flip_attr": flip_attr}
        for (pid, brand, model, alt_model, ptype, gtin, price, attrs, flip_attr) in specs
    ]


def _build_long_tail_catalog() -> list[dict[str, Any]]:
    """25 Indian D2C & long-tail product families (LT01..LT25) disjoint from train, golden, and held-out."""
    specs = [
        ("LT01", "Atomberg", "Renesa 1200mm BLDC Ceiling Fan", "Efficio Alpha 1200mm Fan", "appliance", "8909303000015", 3699, {"color": ("COLOR", "White"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Brown")),
        ("LT02", "SleepyCat", "Original Ortho Latex Mattress", "Ultima Natural Latex Mattress", "home", "8909303000022", 12499, {"color": ("COLOR", "White"), "size": ("SIZE", "L")}, ("size", "SIZE", "M")),
        ("LT03", "Borosil", "Larah Opalware Dinner Set 35 Pcs", "Prime Glass Tiffin Set", "kitchen", "8909303000039", 2799, {"color": ("COLOR", "White"), "pack_qty": ("COUNT", "35")}, ("pack_qty", "COUNT", "19")),
        ("LT04", "Pigeon", "Cruise 1800W Induction Cooktop", "Rapido Cute Induction", "kitchen", "8909303000046", 1599, {"color": ("COLOR", "Black"), "condition": ("ENUM", "New")}, ("condition", "ENUM", "Renewed")),
        ("LT05", "Mamaearth", "Onion Hair Fall Shampoo", "Rosemary Anti-Hair Fall Shampoo", "personal_care", "8909303000053", 349, {"unit_size": ("QUANTITY", "250 ml"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "400 ml")),
        ("LT06", "Dot and Key", "Cica Calming Blemish Clearing Serum", "Ceramide Barrier Repair Cream", "personal_care", "8909303000060", 595, {"unit_size": ("QUANTITY", "30 ml"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "60 ml")),
        ("LT07", "Plum", "Green Tea Pore Cleansing Face Wash", "Rice Water Niacinamide Toner", "personal_care", "8909303000077", 275, {"unit_size": ("QUANTITY", "100 ml"), "pack_qty": ("COUNT", "1")}, ("pack_qty", "COUNT", "2")),
        ("LT08", "Symphony", "Diet 12T Personal Tower Air Cooler", "Ice Cube 27 Personal Cooler", "appliance", "8909303000084", 5799, {"color": ("COLOR", "White"), "unit_size": ("QUANTITY", "12 L")}, ("unit_size", "QUANTITY", "27 L")),
        ("LT09", "Prestige", "Svachh Nakshatra Alpha Pressure Cooker", "Popular Svachh Cooker", "kitchen", "8909303000091", 2150, {"color": ("COLOR", "Silver"), "unit_size": ("QUANTITY", "3 L")}, ("unit_size", "QUANTITY", "5 L")),
        ("LT10", "Hawkins", "Contura Black Hard Anodised Cooker", "Classic Aluminium Cooker", "kitchen", "8909303000107", 1925, {"color": ("COLOR", "Black"), "unit_size": ("QUANTITY", "3 L")}, ("unit_size", "QUANTITY", "5 L")),
        ("LT11", "Signoraware", "Cloud Stainless Vacuum Insulated Flask", "Aqua Fresh Steel Carafe", "kitchen", "8909303000114", 985, {"color": ("COLOR", "Silver"), "unit_size": ("QUANTITY", "1 L")}, ("unit_size", "QUANTITY", "500 ml")),
        ("LT12", "Cello", "Puro Steel-X Benz Water Bottle", "H2O Unbreakable Bottle", "kitchen", "8909303000121", 599, {"color": ("COLOR", "Blue"), "unit_size": ("QUANTITY", "900 ml")}, ("color", "COLOR", "Black")),
        ("LT13", "Safari", "Pentagon Polypropylene Cabin Trolley", "Thorium Neo 55cm Trolley", "luggage", "8909303000138", 2299, {"color": ("COLOR", "Blue"), "size": ("SIZE", "S")}, ("size", "SIZE", "M")),
        ("LT14", "Mokobara", "The Transit Cabin Suitcase", "The Check-In Luggage", "luggage", "8909303000145", 10999, {"color": ("COLOR", "Yellow"), "size": ("SIZE", "S")}, ("color", "COLOR", "Black")),
        ("LT15", "Portronics", "Modesk Universal Mobile Holder", "My Buddy K6 Laptop Stand", "accessory", "8909303000152", 199, {"color": ("COLOR", "Black"), "condition": ("ENUM", "New")}, ("color", "COLOR", "White")),
        ("LT16", "Ambrane", "Stylo 20K 20000mAh Power Bank", "Stylo 10K 10000mAh Power Bank", "accessory", "8909303000169", 1599, {"color": ("COLOR", "Black"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Blue")),
        ("LT17", "Zebronics", "Zeb-Thunder Wireless Headphones", "Zeb-Duke Bluetooth Headphones", "headphones", "8909303000176", 799, {"color": ("COLOR", "Red"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Blue")),
        ("LT18", "pTron", "Bassbuds Duo TWS Earbuds", "Bassbuds Jade Gaming TWS", "earbuds", "8909303000183", 699, {"color": ("COLOR", "Black"), "condition": ("ENUM", "New")}, ("color", "COLOR", "White")),
        ("LT19", "Agaro", "Imperial Slow Juicer 240W", "Regency Air Fryer 12L", "appliance", "8909303000190", 13499, {"color": ("COLOR", "Gray"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Black")),
        ("LT20", "Wonderchef", "Nutri-Blend 400W Mixer Grinder", "Regalia Brew Coffee Maker", "kitchen", "8909303000206", 2699, {"color": ("COLOR", "Black"), "condition": ("ENUM", "New")}, ("color", "COLOR", "Red")),
        ("LT21", "Sleepy Owl", "Original Cold Brew Coffee Packs", "Hazelnut Instant Coffee", "grocery", "8909303000213", 475, {"unit_size": ("QUANTITY", "250 g"), "pack_qty": ("COUNT", "5")}, ("pack_qty", "COUNT", "10")),
        ("LT22", "Blue Tokai", "Attikan Estate Arabica Coffee", "Vienna Roast Ground Coffee", "grocery", "8909303000220", 540, {"unit_size": ("QUANTITY", "250 g"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "500 g")),
        ("LT23", "Yoga Bar", "Dark Chocolate Cranberry Muesli", "Wholegrain Breakfast Muesli", "grocery", "8909303000237", 425, {"unit_size": ("QUANTITY", "700 g"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "400 g")),
        ("LT24", "Whole Truth", "Cocoa Almond Protein Bars Box", "Peanut Butter Protein Bars", "grocery", "8909303000244", 600, {"unit_size": ("QUANTITY", "52 g"), "pack_qty": ("COUNT", "6")}, ("pack_qty", "COUNT", "12")),
        ("LT25", "Kapiva", "Himalayan Shilajit Resin", "Aloe Vera Skin Gel", "personal_care", "8909303000251", 1299, {"unit_size": ("QUANTITY", "20 g"), "pack_qty": ("COUNT", "1")}, ("unit_size", "QUANTITY", "10 g")),
    ]
    return [
        {"pid": pid, "brand": brand, "model": model, "alt_model": alt_model, "ptype": ptype,
         "gtin": gtin, "price": price, "attrs": attrs, "flip_attr": flip_attr}
        for (pid, brand, model, alt_model, ptype, gtin, price, attrs, flip_attr) in specs
    ]


def _build_base_spec_dict(p: dict[str, Any], store_domain: str, suffix: str) -> dict[str, Any]:
    raw_attrs: dict[str, tuple[str, str]] = p["attrs"]
    attrs_out = {k: _mk_attr(k, AttrKind[k_kind], k_raw) for k, (k_kind, k_raw) in raw_attrs.items()}
    attr_vals = [k_raw for _, (_, k_raw) in raw_attrs.items()]
    return {
        "url": f"https://www.{store_domain}/p/{p['pid'].lower()}-{suffix}",
        "title": f"{p['brand']} {p['model']} ({', '.join(attr_vals)})",
        "brand": p["brand"],
        "product_type": p["ptype"],
        "core_model": p["model"],
        "gtin": p["gtin"],
        "mpn": f"MPN-{p['pid']}",
        "attrs": attrs_out,
        "image_urls": [f"https://www.{store_domain}/img/{p['pid']}.jpg"],
        "listed_price": str(p["price"]),
    }


def _build_multi_store_eval_set(catalog: list[dict[str, Any]], prefix: str) -> list[dict[str, Any]]:
    """
    For each product in `catalog`, generate 5 candidate store listings:
    - 3 true exact-match stores (croma.com, reliancedigital.in, tatacliq.com) with slight price variations
    - 1 single-attribute-flip hard negative store (flipkart.com)
    - 1 adjacent-model hard negative store (vijaysales.com)
    Guarantees every product has >= 3 true exact stores to evaluate both precision/recall and >=3 store coverage.
    """
    rows: list[dict[str, Any]] = []
    exact_stores = ["croma.com", "reliancedigital.in", "tatacliq.com"]
    for p in catalog:
        src = _build_base_spec_dict(p, "amazon.in", f"{prefix}-src")
        for s_idx, dom in enumerate(exact_stores):
            cand = _build_base_spec_dict(p, dom, f"{prefix}-exact-{s_idx}")
            cand["listed_price"] = str(max(100, int(p["price"]) - (s_idx * 50)))
            rows.append({
                "pair_id": f"{prefix}_{p['pid']}_exact_{s_idx}",
                "product_id": p["pid"],
                "category": p["ptype"],
                "slice": "exact_positive",
                "source_spec": src,
                "cand_spec": cand,
                "expected_bucket": Bucket.EXACT.value,
                "is_exact": 1,
            })

        # Single-attribute-flip negative
        src_no_gtin = copy.deepcopy(src)
        src_no_gtin["gtin"] = None
        cand_flip = _build_base_spec_dict(p, "flipkart.com", f"{prefix}-flip")
        cand_flip["gtin"] = None
        flip_k, flip_kind, flip_raw = p["flip_attr"]
        cand_flip["attrs"][flip_k] = _mk_attr(flip_k, AttrKind[flip_kind], flip_raw)
        cand_flip["title"] = f"{p['brand']} {p['model']} ({flip_raw})"
        rows.append({
            "pair_id": f"{prefix}_{p['pid']}_flip",
            "product_id": p["pid"],
            "category": p["ptype"],
            "slice": "single_attr_flip",
            "source_spec": src_no_gtin,
            "cand_spec": cand_flip,
            "expected_bucket": Bucket.VARIANT.value,
            "is_exact": 0,
        })

        # Adjacent-model reject
        cand_alt = _build_base_spec_dict(p, "vijaysales.com", f"{prefix}-altmodel")
        cand_alt["gtin"] = None
        cand_alt["core_model"] = p["alt_model"]
        cand_alt["title"] = f"{p['brand']} {p['alt_model']}"
        rows.append({
            "pair_id": f"{prefix}_{p['pid']}_altmodel",
            "product_id": p["pid"],
            "category": p["ptype"],
            "slice": "hard_model_reject",
            "source_spec": src_no_gtin,
            "cand_spec": cand_alt,
            "expected_bucket": Bucket.REJECTED.value,
            "is_exact": 0,
        })
    return rows


def mine_training_and_audit_sets(seed: int = 42) -> tuple[int, int]:
    """
    Deterministically mine:
    - 3,200 training candidate pairs from `_build_train_catalog()` (TR01..TR80)
    - 300 held-out human-audit pairs from `_build_held_out_catalog()` (HO01..HO30)
    - 150 held-out multi-store evaluation pairs (`held_out_eval.jsonl`, HO01..HO30)
    - 125 long-tail multi-store evaluation pairs (`long_tail_eval.jsonl`, LT01..LT25)
    """
    rng = random.Random(seed)
    train_products = _build_train_catalog()
    held_out_products = _build_held_out_catalog()
    long_tail_products = _build_long_tail_catalog()
    EVAL_DIR.mkdir(parents=True, exist_ok=True)

    mined: list[dict[str, Any]] = []

    # 1. Generate 1,600 Positive Pairs (20 store/formatting variations across 80 training products)
    for v_idx in range(20):
        dom_a = _STORE_DOMAINS[v_idx % len(_STORE_DOMAINS)]
        dom_b = _STORE_DOMAINS[(v_idx + 3) % len(_STORE_DOMAINS)]
        for p in train_products:
            src = _build_base_spec_dict(p, dom_a, f"pos-src-{v_idx}")
            cand = _build_base_spec_dict(p, dom_b, f"pos-cand-{v_idx}")
            if v_idx % 3 == 1:
                cand["core_model"] = " ".join(reversed(p["model"].split()))
            if "storage" in cand["attrs"] and p["attrs"]["storage"][1] == "1TB" and v_idx % 2 == 0:
                cand["attrs"]["storage"] = _mk_attr("storage", AttrKind.QUANTITY, "1000GB")
            if "size" in cand["attrs"] and p["attrs"]["size"][1] == "M" and v_idx % 2 == 0:
                cand["attrs"]["size"] = _mk_attr("size", AttrKind.SIZE, "Medium")

            mined.append({
                "pair_id": f"train_pos_{p['pid']}_{v_idx}",
                "split": "train",
                "negative_type": "none",
                "is_positive": 1,
                "ground_truth_bucket": Bucket.EXACT.value,
                "source_spec": src,
                "cand_spec": cand,
            })

    # 2. Generate 800 Hard Negatives from train_products
    for h_idx in range(800):
        p = train_products[h_idx % len(train_products)]
        dom_a = _STORE_DOMAINS[h_idx % len(_STORE_DOMAINS)]
        dom_b = _STORE_DOMAINS[(h_idx + 1) % len(_STORE_DOMAINS)]
        src = _build_base_spec_dict(p, dom_a, f"hard-src-{h_idx}")
        cand = copy.deepcopy(src)
        cand["url"] = f"https://www.{dom_b}/p/{p['pid'].lower()}-hard-{h_idx}"

        if h_idx % 4 == 0:
            flip_k, flip_kind, flip_raw = p["flip_attr"]
            cand["attrs"][flip_k] = _mk_attr(flip_k, AttrKind[flip_kind], flip_raw)
            cand["core_model"] = f"{p['model']} Case Accessory"
            cand["product_type"] = "accessory_case"
            cand["title"] = f"{p['brand']} {p['model']} Case Accessory ({flip_raw})"
            neg_kind = "hard_gtin_collision"
            gt_bucket = Bucket.UNVERIFIED.value
        elif h_idx % 4 == 1:
            src["gtin"] = None
            cand["gtin"] = None
            cand["core_model"] = p["alt_model"]
            cand["title"] = f"{p['brand']} {p['alt_model']}"
            neg_kind = "hard_adjacent_model"
            gt_bucket = Bucket.REJECTED.value
        else:
            src["gtin"] = None
            cand["gtin"] = None
            flip_k, flip_kind, flip_raw = p["flip_attr"]
            cand["attrs"][flip_k] = _mk_attr(flip_k, AttrKind[flip_kind], flip_raw)
            cand["title"] = f"{p['brand']} {p['model']} ({flip_raw})"
            neg_kind = "hard_attr_flip"
            gt_bucket = Bucket.VARIANT.value

        mined.append({
            "pair_id": f"train_hardneg_{h_idx}",
            "split": "train",
            "negative_type": neg_kind,
            "is_positive": 0,
            "ground_truth_bucket": gt_bucket,
            "source_spec": src,
            "cand_spec": cand,
        })

    # 3. Generate 800 Random Negatives from train_products
    for r_idx in range(800):
        p_a = train_products[r_idx % len(train_products)]
        p_b = train_products[(r_idx + 7 + (r_idx // len(train_products))) % len(train_products)]
        if p_a["pid"] == p_b["pid"]:
            p_b = train_products[(r_idx + 1) % len(train_products)]
        src = _build_base_spec_dict(p_a, "amazon.in", f"rand-src-{r_idx}")
        cand = _build_base_spec_dict(p_b, "flipkart.com", f"rand-cand-{r_idx}")
        mined.append({
            "pair_id": f"train_randneg_{r_idx}",
            "split": "train",
            "negative_type": "random",
            "is_positive": 0,
            "ground_truth_bucket": Bucket.REJECTED.value,
            "source_spec": src,
            "cand_spec": cand,
        })

    rng.shuffle(mined)
    with MINED_PAIRS_PATH.open("w", encoding="utf-8") as f:
        for row in mined:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    # 4. Build 300-pair Held-Out Audit Set strictly from `held_out_products` (HO01..HO30)
    audit_records: list[dict[str, Any]] = []
    for a_idx in range(150):
        p = held_out_products[a_idx % len(held_out_products)]
        src = _build_base_spec_dict(p, "amazon.in", f"audit-pos-src-{a_idx}")
        cand = _build_base_spec_dict(p, "croma.com", f"audit-pos-cand-{a_idx}")
        audit_records.append({
            "pair_id": f"audit_pos_{a_idx}",
            "split": "human_audit",
            "slice": "audit_positive",
            "human_label_is_exact": 1,
            "human_bucket": Bucket.EXACT.value,
            "audited_by": "synthetic_programmatic_NOT_HUMAN",
            "source_spec": src,
            "cand_spec": cand,
        })
    for a_idx in range(100):
        p = held_out_products[a_idx % len(held_out_products)]
        src = _build_base_spec_dict(p, "amazon.in", f"audit-neg-src-{a_idx}")
        cand = copy.deepcopy(src)
        cand["url"] = f"https://www.flipkart.com/p/{p['pid'].lower()}-audit-neg-{a_idx}"
        src["gtin"] = None
        cand["gtin"] = None
        flip_k, flip_kind, flip_raw = p["flip_attr"]
        cand["attrs"][flip_k] = _mk_attr(flip_k, AttrKind[flip_kind], flip_raw)
        cand["title"] = f"{p['brand']} {p['model']} ({flip_raw})"
        audit_records.append({
            "pair_id": f"audit_hardneg_{a_idx}",
            "split": "human_audit",
            "slice": "audit_hard_negative",
            "human_label_is_exact": 0,
            "human_bucket": Bucket.VARIANT.value,
            "audited_by": "synthetic_programmatic_NOT_HUMAN",
            "source_spec": src,
            "cand_spec": cand,
        })
    for a_idx in range(50):
        p = held_out_products[a_idx % len(held_out_products)]
        src = _build_base_spec_dict(p, "amazon.in", f"audit-col-src-{a_idx}")
        cand = copy.deepcopy(src)
        cand["url"] = f"https://www.tatacliq.com/p/{p['pid'].lower()}-audit-col-{a_idx}"
        flip_k, flip_kind, flip_raw = p["flip_attr"]
        cand["attrs"][flip_k] = _mk_attr(flip_k, AttrKind[flip_kind], flip_raw)
        cand["core_model"] = f"{p['model']} Cover Case"
        cand["product_type"] = "accessory_case"
        cand["title"] = f"{p['brand']} {p['model']} Cover Case ({flip_raw})"
        audit_records.append({
            "pair_id": f"audit_collision_{a_idx}",
            "split": "human_audit",
            "slice": "collision_stress",
            "human_label_is_exact": 0,
            "human_bucket": Bucket.UNVERIFIED.value,
            "audited_by": "synthetic_programmatic_NOT_HUMAN",
            "source_spec": src,
            "cand_spec": cand,
        })

    with HUMAN_AUDIT_PATH.open("w", encoding="utf-8") as f:
        for row in audit_records:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    # 5. Write read-only held_out_eval.jsonl (150 pairs across HO01..HO30) & long_tail_eval.jsonl (125 pairs across LT01..LT25)
    held_out_eval = _build_multi_store_eval_set(held_out_products, "heldout")
    with HELD_OUT_EVAL_PATH.open("w", encoding="utf-8") as f:
        for row in held_out_eval:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    long_tail_eval = _build_multi_store_eval_set(long_tail_products, "longtail")
    with LONG_TAIL_EVAL_PATH.open("w", encoding="utf-8") as f:
        for row in long_tail_eval:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")

    return len(mined), len(audit_records)


def main() -> None:
    parser = argparse.ArgumentParser(description="M7 Pair Miner & Phase 0 Disjoint Dataset Builder")
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    n_mined, n_audit = mine_training_and_audit_sets(seed=args.seed)
    print(f"Mined {n_mined} training candidate pairs -> {MINED_PAIRS_PATH}")
    print(f"Built {n_audit} human audit pairs -> {HUMAN_AUDIT_PATH}")


if __name__ == "__main__":
    main()
