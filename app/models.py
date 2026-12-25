"""Wyze models and the video paths that can work for them.

local  = on the LAN, through go2rtc (TUTK protocol)
webrtc = through the internet, through go2rtc (Kinesis WebRTC)
lake   = through the internet, through the Agora SDK
Data comes from the go2rtc and docker-wyze-bridge projects.
"""
PATHS = ("local", "webrtc", "lake")
MODELS = {                                                   # model: (name, paths in order of preference)
    "WYZEC1": ("Cam v1", ("local",)), "WYZEC1-JZ": ("Cam v2", ("local",)),
    "WYZE_CAKP2JFUS": ("Cam v3 / Floodlight", ("local",)), "HL_CAM3P": ("Cam v3 Pro", ("local",)),
    "HL_CAM4": ("Cam v4", ("local", "webrtc")), "HL_CFL2": ("Floodlight v2", ("webrtc", "local")),
    "WYZECP1_JEF": ("Cam Pan", ("local",)), "HL_PAN2": ("Cam Pan v2", ("local",)),
    "HL_PAN3": ("Cam Pan v3", ("local",)), "HL_PANP": ("Cam Pan Pro", ("local",)),
    "WVOD1": ("Cam Outdoor", ("local",)), "HL_WCO2": ("Cam Outdoor v2", ("local",)),
    "WYZEDB3": ("Video Doorbell", ("local",)), "HL_DB2": ("Video Doorbell v2", ("local",)),
    "GW_BE1": ("Video Doorbell Pro", ("webrtc",)), "AN_RDB1": ("Video Doorbell Pro 2", ("webrtc",)),
    "GW_DBD": ("Duo Cam Doorbell", ("webrtc",)), "GW_DUO": ("Duo Cam Pan", ("webrtc",)),
    "GW_GC2": ("Cam OG Telephoto", ("webrtc",)), "HL_BC": ("Bulb Cam", ("webrtc",)),
    "LD_CFP": ("Floodlight Pro", ("webrtc",)),
    "ME_WCO3": ("Solar Cam Pan", ("lake",)), "HL_PAN4": ("Cam Pan v4", ("lake",)), "GW_GC1": ("Cam OG", ("lake",)),
}
PTZ = {"ME_WCO3": "lake", "HL_PAN4": "lake",                # pan/tilt, and the path that its commands use
       "WYZECP1_JEF": "local", "HL_PAN2": "local", "HL_PAN3": "local", "HL_PANP": "local"}
LIGHT = {"ME_WCO3": "spotlight", "HL_PAN4": "spotlight", "AN_RSCW": "spotlight", "LD_CFP": "floodlight"}      # from wyzeapy
LEVEL = {"ME_WCO3", "AN_RSCW"}                               # tell the battery level
NAMES = {"AN_RSCW": "Battery Cam Pro", "GW_WC": "Window Cam"}   # no known video path: the app tries each one
BATTERY = {"ME_WCO3", "HL_WCO2", "WVOD1", "AN_RSCW", "AN_RDB1"}
NOTES = {"AN_RSCW": "No known video path", "GW_WC": "No known video path",
         "GW_GC1": "Wyze can require a subscription for this path",
         "WYZEC1": "Works only if the firmware has DTLS", "WYZECP1_JEF": "Works only if the firmware has DTLS",
         "WYZEDB3": "Not confirmed in go2rtc"}


def paths(model, choice="auto"):
    if choice in PATHS:
        return (choice,)
    return MODELS[model][1] if model in MODELS else PATHS     # unknown model: try each one


BLINK = {"owl": "Mini", "hawk": "Mini 2", "lotus": "Doorbell", "doorbell": "Doorbell", "mini": "Mini"}


def info(model, kind="wyze"):
    if kind == "blink":
        return {"model_name": "Blink " + BLINK.get(model, model), "paths": ["blink"], "note": "", "light": False, "talk": False}
    note = NOTES.get(model) or ("" if model in MODELS else "Unknown model. The app tries each video path")
    return {"model_name": MODELS.get(model, (NAMES.get(model, model),))[0], "paths": list(paths(model)), "note": note,
            "light": kind == "wyze" and model in LIGHT, "talk": kind == "wyze" and "lake" in paths(model) and model in MODELS}


def wyze_tracks(c):
    """The camera follows a person itself. If so, this server does not turn the motor."""
    return c.get("kind") == "wyze" and c.get("follow_by") == "wyze" and PTZ.get(c["model"]) in paths(c["model"], c["path"])
