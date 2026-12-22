"""UniFi camera models. Protect knows a model by its ID and its firmware type. The first generation (2013 to 2016) is not in the list."""
import os

# Firmware to report at first: the release versions of 2026-12-17 from fw-update.ubnt.com. Protect shows "update available" for an older version.
# If the list of Protect is different, Protect sends the version that it wants, and the app keeps that one.
FIRMWARE = {"sav837gw": os.environ.get("G5PRO_FIRMWARE", "5.6.29"), "CV25Z": os.environ.get("AIPTZ_FIRMWARE", "5.6.27"),
            "sav539gp": "5.6.31", "s2l": "4.75.66", "s2lm": "4.75.62", "sav532q": "4.75.62"}
OTHER = "5.6.27"
BUILD = "92ebf37.260724.1639"
G5_PRO, AI_PTZ = "0xa598", "0xa604"
MODELS = {                                                    # ID: name, firmware type
    "0xa60e": ("UVC G6 180", "sav539gp"),
    "0xa600": ("UVC G6 Bullet", "sav539g"),
    "0xa06a": ("UVC G6 Bullet Black", "sav539g"),
    "0xa602": ("UVC G6 Dome", "sav539g"),
    "0xa06c": ("UVC G6 Dome Black", "sav539g"),
    "0xa063": ("UVC G6 Entry", "sav539gp"),
    "0xa06d": ("UVC G6 Entry Pro", "sav539gp"),
    "0xa064": ("UVC G6 Entry White", "sav539gp"),
    "0xa603": ("UVC G6 Instant", "sav539g"),
    "0xa605": ("UVC G6 PTZ", "sav539gp"),
    "0xa606": ("UVC G6 PTZ Black", "sav539gp"),
    "0xa60f": ("UVC G6 Pro 360", "sav539gp"),
    "0xa060": ("UVC G6 Pro 360 Black", "sav539gp"),
    "0xa607": ("UVC G6 Pro Bullet", "sav539gp"),
    "0xa608": ("UVC G6 Pro Bullet Black", "sav539gp"),
    "0xa60b": ("UVC G6 Pro Dome", "sav539gp"),
    "0xa60c": ("UVC G6 Pro Dome Black", "sav539gp"),
    "0xa609": ("UVC G6 Pro Turret", "sav539gp"),
    "0xa60a": ("UVC G6 Pro Turret Black", "sav539gp"),
    "0xa601": ("UVC G6 Turret", "sav539g"),
    "0xa06b": ("UVC G6 Turret Black", "sav539g"),
    "0xa5a0": ("UVC AI 360", "cv2x"),
    "0xa5a2": ("UVC AI Bullet", "cv2x"),
    "0xa5b0": ("UVC AI DSLR", "cv22"),
    "0xa5a5": ("UVC AI Dome", "cv2x"),
    "0xa5a7": ("UVC AI LPR", "cv2x"),
    "0xa604": ("UVC AI PTZ Industrial", "CV25Z"),
    "0xa065": ("UVC AI PTZ Industrial White", "CV25Z"),
    "0xa067": ("UVC AI PTZ Precision", "CV25Z"),
    "0xa066": ("UVC AI PTZ Precision White", "CV25Z"),
    "0xa5a4": ("UVC AI Pro", "cv2x"),
    "0xa5a3": ("UVC AI THETA", "cv2x"),
    "0xa5a6": ("UVC AI Turret", "cv2x"),
    "0xa591": ("UVC G5 Bullet", "sav530q"),
    "0xa592": ("UVC G5 Dome", "sav530q"),
    "0xa59d": ("UVC G5 Dome Ultra", "sav530q"),
    "0xa593": ("UVC G5 Flex", "sav530q"),
    "0xa59b": ("UVC G5 PTZ", "sav530q"),
    "0xa598": ("UVC G5 Pro", "sav837gw"),
    "0xa59c": ("UVC G5 Turret Ultra", "sav530q"),
    "0xa061": ("UVC Doorbell Lite", "sav530q"),
    "0xa062": ("UVC Doorbell Lite White", "sav530q"),
    "0xa571": ("UVC G4 Doorbell", "s5l"),
    "0xa574": ("UVC G4 Doorbell Pro", "s5l"),
    "0xa575": ("UVC G4 Doorbell Pro PoE", "s5l"),
    "0xa576": ("UVC G4 Doorbell Pro White", "s5l"),
    "0xa572": ("UVC G4 Bullet", "s5l"),
    "0xa573": ("UVC G4 Dome", "s5l"),
    "0xa595": ("UVC G4 Instant", "sav530q"),
    "0xa564": ("UVC G4 PTZ", "s5l"),
    "0xa563": ("UVC G4 Pro", "s5l"),
    "0xa531": ("UVC G3", "s2l"),
    "0xa533": ("UVC G3 Dome", "s2l"),
    "0xa534": ("UVC G3 Flex", "s2l"),
    "0xa590": ("UVC G3 Instant", "sav532q"),
    "0xa552": ("UVC G3 Micro", "s2lm"),
    "0xa532": ("UVC G3 Pro", "s2l"),
}


def pick(choice, ptz):
    """The ID, name, firmware type and first firmware version. "auto" uses the two models that work best."""
    sysid = choice if choice in MODELS else AI_PTZ if ptz else G5_PRO
    name, platform = MODELS[sysid]
    return sysid, name, platform, FIRMWARE.get(platform, OTHER)
