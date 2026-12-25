"""Minimal ONVIF Profile S device for each camera: discovery, media, PTZ, snapshot, motion events."""
import asyncio, base64, hashlib, hmac, itertools, logging, socket, struct, time, uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from xml.sax.saxutils import escape

from aiohttp import web

from .config import HEIGHTS, second
from .video import jpeg

log = logging.getLogger("onvif")
NS = ('xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:a="http://www.w3.org/2005/08/addressing" '
      'xmlns:tds="http://www.onvif.org/ver10/device/wsdl" xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
      'xmlns:tev="http://www.onvif.org/ver10/events/wsdl" xmlns:tptz="http://www.onvif.org/ver20/ptz/wsdl" '
      'xmlns:tt="http://www.onvif.org/ver10/schema" xmlns:wsnt="http://docs.oasis-open.org/wsn/b-2" '
      'xmlns:wstop="http://docs.oasis-open.org/wsn/t-1" xmlns:tns1="http://www.onvif.org/ver10/topics" '
      'xmlns:ter="http://www.onvif.org/ver10/error" xmlns:xs="http://www.w3.org/2001/XMLSchema"')
OPEN = {"GetSystemDateAndTime", "GetCapabilities", "GetServices", "GetServiceCapabilities", "GetHostname"}
TOPICS = (("RuleEngine/CellMotionDetector/Motion", "IsMotion",
           '<tt:SimpleItem Name="VideoSourceConfigurationToken" Value="vsc"/>'
           '<tt:SimpleItem Name="VideoAnalyticsConfigurationToken" Value="vac"/>'
           '<tt:SimpleItem Name="Rule" Value="MotionRule"/>'),
          ("VideoSource/MotionAlarm", "State", '<tt:SimpleItem Name="Source" Value="vs"/>'))
EVENT_ACTION = {
    "GetEventProperties": "events/wsdl/EventPortType/GetEventPropertiesResponse",
    "CreatePullPointSubscription": "events/wsdl/EventPortType/CreatePullPointSubscriptionResponse",
    "PullMessages": "events/wsdl/PullPointSubscription/PullMessagesResponse",
    "SetSynchronizationPoint": "events/wsdl/PullPointSubscription/SetSynchronizationPointResponse",
}
WSN_ACTION = {"Renew": "SubscriptionManager/RenewResponse", "Unsubscribe": "SubscriptionManager/UnsubscribeResponse"}
VEL = "http://www.onvif.org/ver10/tptz/PanTiltSpaces/VelocityGenericSpace"
REL = "http://www.onvif.org/ver10/tptz/PanTiltSpaces/TranslationGenericSpace"
SPD = "http://www.onvif.org/ver10/tptz/PanTiltSpaces/GenericSpeedSpace"


def local(e):
    return e.tag.rsplit("}", 1)[-1]


def find(e, name):
    return next((x for x in e.iter() if local(x) == name), None) if e is not None else None


def text(e, name, default=""):
    x = find(e, name)
    return (x.text or "").strip() if x is not None else default


def iso(t=None):
    return (t or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")


def duration(s, default):
    """Seconds in a simple xs:duration (PT1M30S)."""
    import re
    m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:([\d.]+)S)?", s or "")
    if not m or not any(m.groups()):
        return default
    h, mi, se = (float(x or 0) for x in m.groups())
    return h * 3600 + mi * 60 + se


def direction(x, y):
    """One direction, or two if the user moves diagonally: "left up"."""
    if abs(x) < 0.02 and abs(y) < 0.02:
        return None
    both = [(abs(x), "right" if x > 0 else "left"), (abs(y), "up" if y > 0 else "down")]
    both.sort(key=lambda b: -b[0])                            # the larger one first, for a motor that has one direction at a time
    return " ".join(d for v, d in both if v >= 0.4 * both[0][0])


class Fault(Exception):
    def __init__(self, sub, reason, status=400):
        super().__init__(reason)
        self.sub, self.reason, self.status = sub, reason, status


class Subscription:
    def __init__(self, cam):
        self.cam, self.q, self.expires = cam, asyncio.Queue(), 0
        self.initial = True
        cam.listeners.add(self.q)

    def close(self):
        self.cam.listeners.discard(self.q)


class Device:
    """ONVIF endpoint for one camera."""

    def __init__(self, cam, cfg, host, port, rtsp_port):
        self.cam, self.cfg, self.host, self.port, self.rtsp_port = cam, cfg, host, port, rtsp_port
        self.uuid = str(uuid.uuid5(uuid.NAMESPACE_URL, "wyze-protect-bridge/" + cam.c["id"]))
        self.snap = hashlib.sha256((cfg["secret"] + cam.c["id"]).encode()).hexdigest()[:24]
        self.subs, self.ids, self.runner = {}, itertools.count(1), None
        self.ptz_timer = None

    async def start(self, bind):
        app = web.Application(client_max_size=256 * 1024)
        app.router.add_post("/onvif/{tail:.*}", self.handle)
        app.router.add_get("/snapshot.jpg", self.snapshot)
        self.runner = web.AppRunner(app, access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, bind, self.port).start()

    async def stop(self):
        for s in self.subs.values():
            s.close()
        if self.runner:
            await self.runner.cleanup()

    @property
    def base(self):
        return f"http://{self.host}" + ("" if self.port == 80 else f":{self.port}")

    async def snapshot(self, req):
        if not hmac.compare_digest(req.query.get("t", ""), self.snap):
            raise web.HTTPForbidden()
        body = await asyncio.get_running_loop().run_in_executor(None, jpeg, self.cam.out, 1280)
        return web.Response(body=body, content_type="image/jpeg")

    def authorized(self, env):
        tok = find(env, "UsernameToken")
        if tok is None:
            return False
        pw, nonce, created = find(tok, "Password"), text(tok, "Nonce"), text(tok, "Created")
        want = self.cfg["onvif"]
        if pw is None or not hmac.compare_digest(text(tok, "Username").encode(), want["user"].encode()):
            return False
        if not pw.get("Type", "").endswith("PasswordDigest"):
            return hmac.compare_digest((pw.text or "").encode(), want["password"].encode())
        try:
            raw = base64.b64decode(nonce)
        except ValueError:
            return False
        good = base64.b64encode(hashlib.sha1(raw + created.encode() + want["password"].encode()).digest())
        return hmac.compare_digest(good, (pw.text or "").strip().encode())

    async def handle(self, req):
        raw = await req.read()
        action, headers = "", ""
        try:
            if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
                raise Fault("ter:WellFormed", "DTD is not allowed")
            try:
                env = ET.fromstring(raw)
                op = next(iter(next(x for x in env if local(x) == "Body")))
            except (ET.ParseError, StopIteration):
                raise Fault("ter:WellFormed", "Bad request")
            action = local(op)
            mid = text(env, "MessageID")
            if action in EVENT_ACTION or action in WSN_ACTION:
                uri = ("http://www.onvif.org/ver10/" + EVENT_ACTION[action] if action in EVENT_ACTION
                       else "http://docs.oasis-open.org/wsn/bw-2/" + WSN_ACTION[action])
                headers = f"<a:Action>{uri}</a:Action>" + (f"<a:RelatesTo>{escape(mid)}</a:RelatesTo>" if mid else "")
            if action not in OPEN and not self.authorized(env):
                raise Fault("ter:NotAuthorized", "Sender not authorized")
            body = await self.call(action, op, req)
            status = 200
        except Fault as f:
            log.debug("%s %s: %s", self.host, action, f.reason)
            headers, status = "", f.status
            body = (f"<s:Fault><s:Code><s:Value>s:Sender</s:Value><s:Subcode><s:Value>{f.sub}</s:Value></s:Subcode></s:Code>"
                    f'<s:Reason><s:Text xml:lang="en">{escape(f.reason)}</s:Text></s:Reason></s:Fault>')
        return web.Response(status=status, content_type="application/soap+xml", charset="utf-8",
                            text=f'<?xml version="1.0" encoding="UTF-8"?><s:Envelope {NS}><s:Header>{headers}</s:Header>'
                                 f"<s:Body>{body}</s:Body></s:Envelope>")

    async def call(self, action, op, req):
        svc = req.path.rsplit("/", 1)[-1]
        if action == "GetServiceCapabilities":
            return self.service_capabilities(op)
        if action == "GetConfigurations" or action == "GetConfiguration":
            return self.ptz_configurations(action)
        if action == "SetSynchronizationPoint" and "/sub/" not in req.path:
            return "<trt:SetSynchronizationPointResponse/>"
        fn = getattr(self, "do_" + action, None)
        if not fn:
            raise Fault("ter:ActionNotSupported", f"{action} is not supported")
        r = fn(op, svc)
        return await r if asyncio.iscoroutine(r) else r

    # ---- device
    def do_GetSystemDateAndTime(self, op, _):
        n = datetime.now(timezone.utc)
        t = (f"<tt:Time><tt:Hour>{n.hour}</tt:Hour><tt:Minute>{n.minute}</tt:Minute><tt:Second>{n.second}</tt:Second></tt:Time>"
             f"<tt:Date><tt:Year>{n.year}</tt:Year><tt:Month>{n.month}</tt:Month><tt:Day>{n.day}</tt:Day></tt:Date>")
        return ("<tds:GetSystemDateAndTimeResponse><tds:SystemDateAndTime><tt:DateTimeType>NTP</tt:DateTimeType>"
                "<tt:DaylightSavings>false</tt:DaylightSavings><tt:TimeZone><tt:TZ>UTC0</tt:TZ></tt:TimeZone>"
                f"<tt:UTCDateTime>{t}</tt:UTCDateTime></tds:SystemDateAndTime></tds:GetSystemDateAndTimeResponse>")

    def do_SetSystemDateAndTime(self, op, _):
        return "<tds:SetSystemDateAndTimeResponse/>"

    def do_GetDeviceInformation(self, op, _):
        c = self.cam.c
        return ("<tds:GetDeviceInformationResponse><tds:Manufacturer>Wyze</tds:Manufacturer>"
                f"<tds:Model>{escape(c['model'] or 'Camera')}</tds:Model><tds:FirmwareVersion>1.0</tds:FirmwareVersion>"
                f"<tds:SerialNumber>{c['vmac'].replace(':', '')}</tds:SerialNumber><tds:HardwareId>bridge</tds:HardwareId>"
                "</tds:GetDeviceInformationResponse>")

    def do_GetCapabilities(self, op, _):
        b = self.base
        return (f"<tds:GetCapabilitiesResponse><tds:Capabilities><tt:Device><tt:XAddr>{b}/onvif/device_service</tt:XAddr></tt:Device>"
                f"<tt:Events><tt:XAddr>{b}/onvif/event_service</tt:XAddr><tt:WSSubscriptionPolicySupport>false</tt:WSSubscriptionPolicySupport>"
                "<tt:WSPullPointSupport>true</tt:WSPullPointSupport><tt:WSPausableSubscriptionManagerInterfaceSupport>false"
                "</tt:WSPausableSubscriptionManagerInterfaceSupport></tt:Events>"
                f"<tt:Media><tt:XAddr>{b}/onvif/media_service</tt:XAddr><tt:StreamingCapabilities><tt:RTPMulticast>false</tt:RTPMulticast>"
                "<tt:RTP_TCP>true</tt:RTP_TCP><tt:RTP_RTSP_TCP>true</tt:RTP_RTSP_TCP></tt:StreamingCapabilities></tt:Media>"
                + (f"<tt:PTZ><tt:XAddr>{b}/onvif/ptz_service</tt:XAddr></tt:PTZ>" if self.cam.has_ptz else "")
                + "</tds:Capabilities></tds:GetCapabilitiesResponse>")

    def do_GetServices(self, op, _):
        def s(ns, path):
            return (f"<tds:Service><tds:Namespace>http://www.onvif.org/{ns}</tds:Namespace><tds:XAddr>{self.base}/onvif/{path}</tds:XAddr>"
                    "<tds:Version><tt:Major>2</tt:Major><tt:Minor>5</tt:Minor></tds:Version></tds:Service>")
        return ("<tds:GetServicesResponse>" + s("ver10/device/wsdl", "device_service") + s("ver10/media/wsdl", "media_service")
                + s("ver10/events/wsdl", "event_service") + (s("ver20/ptz/wsdl", "ptz_service") if self.cam.has_ptz else "") + "</tds:GetServicesResponse>")

    def service_capabilities(self, op):
        ns = op.tag
        if "events" in ns:
            p, c = "tev", '<tev:Capabilities WSPullPointSupport="true" WSSubscriptionPolicySupport="false" MaxPullPoints="10"/>'
        elif "media" in ns:
            p, c = "trt", ('<trt:Capabilities SnapshotUri="true"><trt:ProfileCapabilities MaximumNumberOfProfiles="2"/>'
                           '<trt:StreamingCapabilities RTPMulticast="false" RTP_TCP="true" RTP_RTSP_TCP="true"/></trt:Capabilities>')
        elif "ptz" in ns:
            p, c = "tptz", '<tptz:Capabilities MoveStatus="false" StatusPosition="false"/>'
        else:
            p, c = "tds", ('<tds:Capabilities><tds:Network/><tds:Security UsernameToken="true" HttpDigest="false"/><tds:System/>'
                           "</tds:Capabilities>")
        return f"<{p}:GetServiceCapabilitiesResponse>{c}</{p}:GetServiceCapabilitiesResponse>"

    def scopes(self):
        n = "".join(ch if ch.isascii() and (ch.isalnum() or ch in "-_") else "_" for ch in self.cam.c["name"])
        return [f"onvif://www.onvif.org/{x}" for x in
                ("type/video_encoder", *(["type/ptz"] if self.cam.has_ptz else []), "Profile/Streaming", "hardware/Wyze", "name/" + n, "location/home")]

    def do_GetScopes(self, op, _):
        return "<tds:GetScopesResponse>" + "".join(
            f"<tds:Scopes><tt:ScopeDef>Fixed</tt:ScopeDef><tt:ScopeItem>{s}</tt:ScopeItem></tds:Scopes>"
            for s in self.scopes()) + "</tds:GetScopesResponse>"

    def do_GetHostname(self, op, _):
        return ("<tds:GetHostnameResponse><tds:HostnameInformation><tt:FromDHCP>false</tt:FromDHCP>"
                f"<tt:Name>{self.cam.c['id'].lower().replace('_', '-')}</tt:Name></tds:HostnameInformation></tds:GetHostnameResponse>")

    def do_GetNetworkInterfaces(self, op, _):
        return ('<tds:GetNetworkInterfacesResponse><tds:NetworkInterfaces token="eth0"><tt:Enabled>true</tt:Enabled><tt:Info>'
                f"<tt:Name>eth0</tt:Name><tt:HwAddress>{self.cam.c['vmac']}</tt:HwAddress><tt:MTU>1500</tt:MTU></tt:Info>"
                "<tt:IPv4><tt:Enabled>true</tt:Enabled><tt:Config><tt:Manual>"
                f"<tt:Address>{self.host}</tt:Address><tt:PrefixLength>24</tt:PrefixLength></tt:Manual><tt:DHCP>false</tt:DHCP>"
                "</tt:Config></tt:IPv4></tds:NetworkInterfaces></tds:GetNetworkInterfacesResponse>")

    def do_GetNetworkProtocols(self, op, _):
        def p(n, port):
            return (f"<tds:NetworkProtocols><tt:Name>{n}</tt:Name><tt:Enabled>true</tt:Enabled><tt:Port>{port}</tt:Port>"
                    "</tds:NetworkProtocols>")
        return "<tds:GetNetworkProtocolsResponse>" + p("HTTP", self.port) + p("RTSP", self.rtsp_port) + "</tds:GetNetworkProtocolsResponse>"

    def do_GetUsers(self, op, _):
        return (f"<tds:GetUsersResponse><tds:User><tt:Username>{escape(self.cfg['onvif']['user'])}</tt:Username>"
                "<tt:UserLevel>Administrator</tt:UserLevel></tds:User></tds:GetUsersResponse>")

    # ---- media
    def dims(self, name):
        c = self.cam.c
        return (HEIGHTS[c["height"]], c["height"], c["bitrate"]) if name == "main" else second(c)

    def source_config(self, tag="tt:VideoSourceConfiguration"):
        w, h, _ = self.dims("main")
        return (f'<{tag} token="vsc"><tt:Name>Source</tt:Name><tt:UseCount>2</tt:UseCount><tt:SourceToken>vs</tt:SourceToken>'
                f'<tt:Bounds x="0" y="0" width="{w}" height="{h}"/></{tag}>')

    def encoder(self, name, tag="tt:VideoEncoderConfiguration"):
        w, h, r = self.dims(name)
        fps = self.cam.c["fps"]
        return (f'<{tag} token="enc_{name}"><tt:Name>{name}</tt:Name><tt:UseCount>1</tt:UseCount><tt:Encoding>H264</tt:Encoding>'
                f"<tt:Resolution><tt:Width>{w}</tt:Width><tt:Height>{h}</tt:Height></tt:Resolution><tt:Quality>4</tt:Quality>"
                f"<tt:RateControl><tt:FrameRateLimit>{fps}</tt:FrameRateLimit><tt:EncodingInterval>1</tt:EncodingInterval>"
                f"<tt:BitrateLimit>{r}</tt:BitrateLimit></tt:RateControl><tt:H264><tt:GovLength>{fps * 2}</tt:GovLength>"
                "<tt:H264Profile>Main</tt:H264Profile></tt:H264><tt:Multicast><tt:Address><tt:Type>IPv4</tt:Type>"
                "<tt:IPv4Address>0.0.0.0</tt:IPv4Address></tt:Address><tt:Port>0</tt:Port><tt:TTL>1</tt:TTL><tt:AutoStart>false"
                f"</tt:AutoStart></tt:Multicast><tt:SessionTimeout>PT60S</tt:SessionTimeout></{tag}>")

    def ptz_config(self, tag="tt:PTZConfiguration"):
        return (f'<{tag} token="ptz"><tt:Name>PTZ</tt:Name><tt:UseCount>2</tt:UseCount><tt:NodeToken>node</tt:NodeToken>'
                f"<tt:DefaultContinuousPanTiltVelocitySpace>{VEL}</tt:DefaultContinuousPanTiltVelocitySpace>"
                f'<tt:DefaultPTZSpeed><tt:PanTilt x="1" y="1" space="{SPD}"/></tt:DefaultPTZSpeed>'
                f"<tt:DefaultPTZTimeout>PT5S</tt:DefaultPTZTimeout></{tag}>")

    def profile(self, name, tag):
        # Element order comes from the ONVIF schema.
        return (f'<{tag} token="{name}" fixed="true"><tt:Name>{name}</tt:Name>' + self.source_config() + self.encoder(name)
                + (self.ptz_config() if self.cam.has_ptz else "") + f"</{tag}>")

    def do_GetProfiles(self, op, _):
        return ("<trt:GetProfilesResponse>" + self.profile("main", "trt:Profiles") + self.profile("sub", "trt:Profiles")
                + "</trt:GetProfilesResponse>")

    def which(self, op, field="ProfileToken"):
        t = text(op, field, "main").removeprefix("enc_") or "main"
        if t not in ("main", "sub"):
            raise Fault("ter:InvalidArgVal", "Unknown token")
        return t

    def do_GetProfile(self, op, _):
        return "<trt:GetProfileResponse>" + self.profile(self.which(op), "trt:Profile") + "</trt:GetProfileResponse>"

    def do_GetStreamUri(self, op, _):
        u = f"rtsp://{self.host}:{self.rtsp_port}/{self.cam.c['id']}/{self.which(op)}"
        return (f"<trt:GetStreamUriResponse><trt:MediaUri><tt:Uri>{u}</tt:Uri><tt:InvalidAfterConnect>false</tt:InvalidAfterConnect>"
                "<tt:InvalidAfterReboot>false</tt:InvalidAfterReboot><tt:Timeout>PT0S</tt:Timeout></trt:MediaUri></trt:GetStreamUriResponse>")

    def do_GetSnapshotUri(self, op, _):
        return (f"<trt:GetSnapshotUriResponse><trt:MediaUri><tt:Uri>{self.base}/snapshot.jpg?t={self.snap}</tt:Uri>"
                "<tt:InvalidAfterConnect>false</tt:InvalidAfterConnect><tt:InvalidAfterReboot>false</tt:InvalidAfterReboot>"
                "<tt:Timeout>PT0S</tt:Timeout></trt:MediaUri></trt:GetSnapshotUriResponse>")

    def do_GetVideoSources(self, op, _):
        w, h, _r = self.dims("main")
        return (f'<trt:GetVideoSourcesResponse><trt:VideoSources token="vs"><tt:Framerate>{self.cam.c["fps"]}</tt:Framerate>'
                f"<tt:Resolution><tt:Width>{w}</tt:Width><tt:Height>{h}</tt:Height></tt:Resolution></trt:VideoSources></trt:GetVideoSourcesResponse>")

    def do_GetVideoSourceConfigurations(self, op, _):
        return ("<trt:GetVideoSourceConfigurationsResponse>" + self.source_config("trt:Configurations")
                + "</trt:GetVideoSourceConfigurationsResponse>")

    def do_GetVideoSourceConfiguration(self, op, _):
        return ("<trt:GetVideoSourceConfigurationResponse>" + self.source_config("trt:Configuration")
                + "</trt:GetVideoSourceConfigurationResponse>")

    def do_GetVideoEncoderConfigurations(self, op, _):
        return ("<trt:GetVideoEncoderConfigurationsResponse>" + self.encoder("main", "trt:Configurations")
                + self.encoder("sub", "trt:Configurations") + "</trt:GetVideoEncoderConfigurationsResponse>")

    def do_GetVideoEncoderConfiguration(self, op, _):
        return ("<trt:GetVideoEncoderConfigurationResponse>" + self.encoder(self.which(op, "ConfigurationToken"), "trt:Configuration")
                + "</trt:GetVideoEncoderConfigurationResponse>")

    def do_GetVideoEncoderConfigurationOptions(self, op, _):
        t = text(op, "ConfigurationToken") or text(op, "ProfileToken")
        w, h, _r = self.dims("sub" if t.endswith("sub") else "main")
        f = self.cam.c["fps"]

        def rng(n, a, b):
            return f"<tt:{n}><tt:Min>{a}</tt:Min><tt:Max>{b}</tt:Max></tt:{n}>"
        return ("<trt:GetVideoEncoderConfigurationOptionsResponse><trt:Options>" + rng("QualityRange", 1, 5) + "<tt:H264>"
                f"<tt:ResolutionsAvailable><tt:Width>{w}</tt:Width><tt:Height>{h}</tt:Height></tt:ResolutionsAvailable>"
                + rng("GovLengthRange", f * 2, f * 2) + rng("FrameRateRange", f, f) + rng("EncodingIntervalRange", 1, 1)
                + "<tt:H264ProfilesSupported>Main</tt:H264ProfilesSupported></tt:H264></trt:Options>"
                "</trt:GetVideoEncoderConfigurationOptionsResponse>")

    def do_SetVideoEncoderConfiguration(self, op, _):
        return "<trt:SetVideoEncoderConfigurationResponse/>"       # quality is set in the bridge app

    def do_GetAudioSources(self, op, _):
        return "<trt:GetAudioSourcesResponse/>"

    def do_GetAudioEncoderConfigurations(self, op, _):
        return "<trt:GetAudioEncoderConfigurationsResponse/>"

    # ---- PTZ
    def node(self, tag):
        def r(n, uri, speed=False):
            y = "" if speed else "<tt:YRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:YRange>"
            return f"<tt:{n}><tt:URI>{uri}</tt:URI><tt:XRange><tt:Min>{0 if speed else -1}</tt:Min><tt:Max>1</tt:Max></tt:XRange>{y}</tt:{n}>"
        return (f'<{tag} token="node" FixedHomePosition="false"><tt:Name>PTZ</tt:Name><tt:SupportedPTZSpaces>'
                + r("RelativePanTiltTranslationSpace", REL) + r("ContinuousPanTiltVelocitySpace", VEL) + r("PanTiltSpeedSpace", SPD, True)
                + "</tt:SupportedPTZSpaces><tt:MaximumNumberOfPresets>0</tt:MaximumNumberOfPresets><tt:HomeSupported>false</tt:HomeSupported>"
                f"</{tag}>")

    def do_GetNodes(self, op, _):
        return "<tptz:GetNodesResponse>" + self.node("tptz:PTZNode") + "</tptz:GetNodesResponse>"

    def do_GetNode(self, op, _):
        return "<tptz:GetNodeResponse>" + self.node("tptz:PTZNode") + "</tptz:GetNodeResponse>"

    def ptz_configurations(self, action):
        return f"<tptz:{action}Response>" + self.ptz_config("tptz:PTZConfiguration") + f"</tptz:{action}Response>"

    def do_GetConfigurationOptions(self, op, _):
        return ("<tptz:GetConfigurationOptionsResponse><tptz:PTZConfigurationOptions><tt:Spaces><tt:ContinuousPanTiltVelocitySpace>"
                f"<tt:URI>{VEL}</tt:URI><tt:XRange><tt:Min>-1</tt:Min><tt:Max>1</tt:Max></tt:XRange><tt:YRange><tt:Min>-1</tt:Min>"
                "<tt:Max>1</tt:Max></tt:YRange></tt:ContinuousPanTiltVelocitySpace></tt:Spaces><tt:PTZTimeout><tt:Min>PT1S</tt:Min>"
                "<tt:Max>PT30S</tt:Max></tt:PTZTimeout></tptz:PTZConfigurationOptions></tptz:GetConfigurationOptionsResponse>")

    def do_GetPresets(self, op, _):
        return "<tptz:GetPresetsResponse/>"

    def do_GetStatus(self, op, _):
        moving = "MOVING" if self.ptz_timer else "IDLE"
        return (f"<tptz:GetStatusResponse><tptz:PTZStatus><tt:MoveStatus><tt:PanTilt>{moving}</tt:PanTilt></tt:MoveStatus>"
                f"<tt:UtcTime>{iso()}</tt:UtcTime></tptz:PTZStatus></tptz:GetStatusResponse>")

    def move(self, op, seconds):
        v = find(op, "PanTilt")
        try:
            d = direction(float(v.get("x", 0)), float(v.get("y", 0))) if v is not None else None
        except ValueError:
            raise Fault("ter:InvalidArgVal", "Bad number")
        self.halt()
        if d:
            self.cam.ptz("move-position", {"direction": d, "step": 1000})
            self.ptz_timer = asyncio.get_running_loop().call_later(seconds, self.halt)

    def halt(self):
        if self.ptz_timer:
            self.ptz_timer.cancel()
            self.ptz_timer = None
            self.cam.ptz("stop-move-position", {})

    def do_ContinuousMove(self, op, _):
        self.move(op, min(30, max(0.5, duration(text(op, "Timeout"), 10))))
        return "<tptz:ContinuousMoveResponse/>"

    def do_RelativeMove(self, op, _):
        self.move(op, 0.6)
        return "<tptz:RelativeMoveResponse/>"

    def do_Stop(self, op, _):
        self.halt()
        return "<tptz:StopResponse/>"

    # ---- events
    def do_GetEventProperties(self, op, _):
        def topic(path, item, source):
            names = path.split("/")
            src = "".join(f'<tt:SimpleItemDescription Name="{n}" Type="tt:ReferenceToken"/>' for n in source)
            d = (f'<tt:MessageDescription IsProperty="true"><tt:Source>{src}</tt:Source><tt:Data>'
                 f'<tt:SimpleItemDescription Name="{item}" Type="xs:boolean"/></tt:Data></tt:MessageDescription>')
            o = "".join(f"<{'tns1:' if i == 0 else ''}{n}{' wstop:topic=' + chr(34) + 'true' + chr(34) if i == len(names) - 1 else ''}>"
                        for i, n in enumerate(names))
            return o + d + "".join(f"</{'tns1:' if n == names[0] else ''}{n}>" for n in reversed(names))
        return ("<tev:GetEventPropertiesResponse><tev:TopicNamespaceLocation>http://www.onvif.org/onvif/ver10/topics/topicns.xml"
                "</tev:TopicNamespaceLocation><wsnt:FixedTopicSet>true</wsnt:FixedTopicSet><wstop:TopicSet>"
                + topic(TOPICS[0][0], "IsMotion", ("VideoSourceConfigurationToken", "VideoAnalyticsConfigurationToken", "Rule"))
                + topic(TOPICS[1][0], "State", ("Source",)) + "</wstop:TopicSet>"
                "<wsnt:TopicExpressionDialect>http://www.onvif.org/ver10/tev/topicExpression/ConcreteSet</wsnt:TopicExpressionDialect>"
                "<wsnt:TopicExpressionDialect>http://docs.oasis-open.org/wsn/t-1/TopicExpression/Concrete</wsnt:TopicExpressionDialect>"
                "<tev:MessageContentFilterDialect>http://www.onvif.org/ver10/tev/messageContentFilter/ItemFilter</tev:MessageContentFilterDialect>"
                "<tev:MessageContentSchemaLocation>http://www.onvif.org/onvif/ver10/schema/onvif.xsd</tev:MessageContentSchemaLocation>"
                "</tev:GetEventPropertiesResponse>")

    def times(self, sub, p="wsnt"):
        t = datetime.fromtimestamp(sub.expires, timezone.utc)
        return f"<{p}:CurrentTime>{iso()}</{p}:CurrentTime><{p}:TerminationTime>{iso(t)}</{p}:TerminationTime>"

    def expiry(self, s):
        """TerminationTime is a duration or a date."""
        if s and not s.startswith("P"):
            try:
                t = datetime.fromisoformat(s.replace("Z", "+00:00"))
                return min(3600, max(10, ((t if t.tzinfo else t.replace(tzinfo=timezone.utc)) - datetime.now(timezone.utc)) / timedelta(seconds=1)))
            except ValueError:
                pass
        return min(3600, max(10, duration(s, 60)))

    def do_CreatePullPointSubscription(self, op, _):
        self.sweep()
        if len(self.subs) >= 10:
            self.subs.pop(min(self.subs, key=lambda k: self.subs[k].expires)).close()
        n, sub = str(next(self.ids)), Subscription(self.cam)
        sub.expires = time.time() + self.expiry(text(op, "InitialTerminationTime"))
        self.subs[n] = sub
        log.info("%s: Protect subscribed to motion events", self.cam.c["name"])
        return (f"<tev:CreatePullPointSubscriptionResponse><tev:SubscriptionReference><a:Address>{self.base}/onvif/sub/{n}</a:Address>"
                f"</tev:SubscriptionReference>{self.times(sub)}</tev:CreatePullPointSubscriptionResponse>")

    def sweep(self):
        for k in [k for k, s in self.subs.items() if s.expires < time.time()]:
            self.subs.pop(k).close()

    def sub(self, svc):
        self.sweep()
        if svc not in self.subs:
            raise Fault("ter:InvalidArgVal", "Unknown subscription")
        return self.subs[svc]

    def do_Renew(self, op, svc):
        s = self.sub(svc)
        s.expires = time.time() + self.expiry(text(op, "TerminationTime"))
        return f"<wsnt:RenewResponse>{self.times(s)}</wsnt:RenewResponse>"

    def do_Unsubscribe(self, op, svc):
        self.sub(svc).close()
        self.subs.pop(svc)
        return "<wsnt:UnsubscribeResponse/>"

    def do_SetSynchronizationPoint(self, op, svc):
        s = self.sub(svc)
        s.initial = True
        return "<tev:SetSynchronizationPointResponse/>"

    async def do_PullMessages(self, op, svc):
        s = self.sub(svc)
        wait = min(60, duration(text(op, "Timeout"), 5))
        s.expires = max(s.expires, time.time() + wait + 60)
        msgs = []
        if s.initial:
            s.initial = False
            msgs += self.notify(self.cam.flag, "Initialized")
        else:
            try:
                msgs += self.notify(await asyncio.wait_for(s.q.get(), wait), "Changed")
            except asyncio.TimeoutError:
                pass
        while not s.q.empty():
            msgs += self.notify(s.q.get_nowait(), "Changed")
        return f"<tev:PullMessagesResponse>{self.times(s, 'tev')}{''.join(msgs)}</tev:PullMessagesResponse>"

    def notify(self, on, kind):
        return [f'<wsnt:NotificationMessage><wsnt:Topic Dialect="http://www.onvif.org/ver10/tev/topicExpression/ConcreteSet">tns1:{t}</wsnt:Topic>'
                f'<wsnt:Message><tt:Message UtcTime="{iso()}" PropertyOperation="{kind}"><tt:Source>{src}</tt:Source><tt:Data>'
                f'<tt:SimpleItem Name="{item}" Value="{str(on).lower()}"/></tt:Data></tt:Message></wsnt:Message></wsnt:NotificationMessage>'
                for t, item, src in TOPICS]


class Discovery(asyncio.DatagramProtocol):
    """WS-Discovery on one interface, so that Protect finds the camera by itself."""

    def __init__(self, device):
        self.d = device

    @classmethod
    async def start(cls, device, ifname, address):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if ifname:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, ifname.encode())
        s.bind(("", 3702))
        s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                     struct.pack("4s4s", socket.inet_aton("239.255.255.250"), socket.inet_aton(address)))
        s.setblocking(False)
        t, _ = await asyncio.get_running_loop().create_datagram_endpoint(lambda: cls(device), sock=s)
        return t

    def connection_made(self, transport):
        self.t = transport

    def datagram_received(self, data, addr):
        r = probe_reply(self.d, data)
        if r:
            self.t.sendto(r.encode(), addr)


def probe_reply(d, data):
    if b"<!DOCTYPE" in data:
        return None
    try:
        env = ET.fromstring(data)
    except ET.ParseError:
        return None
    probe = find(env, "Probe")
    if probe is None:
        return None
    types = text(probe, "Types")
    if types and "NetworkVideoTransmitter" not in types and "Device" not in types:
        return None
    return ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
            'xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing" xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" '
            'xmlns:dn="http://www.onvif.org/ver10/network/wsdl" xmlns:tds="http://www.onvif.org/ver10/device/wsdl"><s:Header>'
            f"<w:MessageID>uuid:{uuid.uuid4()}</w:MessageID><w:RelatesTo>{escape(text(env, 'MessageID'))}</w:RelatesTo>"
            "<w:To>http://schemas.xmlsoap.org/ws/2004/08/addressing/role/anonymous</w:To>"
            "<w:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/ProbeMatches</w:Action></s:Header><s:Body><d:ProbeMatches>"
            f"<d:ProbeMatch><w:EndpointReference><w:Address>urn:uuid:{d.uuid}</w:Address></w:EndpointReference>"
            f"<d:Types>dn:NetworkVideoTransmitter tds:Device</d:Types><d:Scopes>{' '.join(d.scopes())}</d:Scopes>"
            f"<d:XAddrs>{d.base}/onvif/device_service</d:XAddrs><d:MetadataVersion>1</d:MetadataVersion>"
            "</d:ProbeMatch></d:ProbeMatches></s:Body></s:Envelope>")
