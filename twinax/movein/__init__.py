"""Move to twinax from the lab platform you use (EVE-NG, PNETLab, GNS3): readers that list everything to bring.

    plan = movein.scan("/mnt/old-disk")      # or an extracted backup, or a GNS3 project folder
    plan.to_dict()                           # labs, disks, images, accounts, host networks... and what cannot come
"""
from .common import Ctx, Item, Plan, Source, detect, scan

__all__ = ["Ctx", "Item", "Plan", "Source", "detect", "scan"]
