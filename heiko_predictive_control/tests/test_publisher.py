from heiko_predictive_control.publisher import MQTTPublisher


class FakeClient:
    def __init__(self):
        self.published = []

    def publish(self, topic, payload, retain=False):
        self.published.append((topic, payload, retain))


def make():
    pub = MQTTPublisher("h", 1883, "", "", "0.0.0")
    pub._client = FakeClient()
    pub._connected = True
    return pub, pub._client


def by_slug(client):
    return {t.rsplit("/", 1)[-1]: p for t, p, _ in client.published}


def test_missing_values_are_skipped():
    pub, client = make()
    pub.publish_values({"attic_phase": "utrzymanie"})
    assert by_slug(client) == {"attic_phase": "utrzymanie"}


def test_none_clears_sticky_sensors_with_none_payload():
    # bez tego retained „planowany start" z poprzedniego dnia wisi po końcu okna
    pub, client = make()
    pub.publish_values({"attic_planned_start": None, "attic_ac_setpoint_cmd": None,
                        "attic_offset": None})
    assert by_slug(client) == {"attic_planned_start": "None", "attic_ac_setpoint_cmd": "None"}


def test_binary_values_map_to_on_off():
    pub, client = make()
    pub.publish_values({"attic_owned": True, "heiko_write_enabled": False})
    assert by_slug(client) == {"attic_owned": "on", "heiko_write_enabled": "off"}


class NoBrokerClient(FakeClient):
    """Brokera nie ma przy starcie: `connect` rzuca, `connect_async` tylko zapamiętuje adres."""

    def __init__(self):
        super().__init__()
        self.calls, self.on_connect = [], None

    def connect(self, *args, **kwargs):
        raise ConnectionRefusedError

    def connect_async(self, host, port, keepalive=60):
        self.calls.append("connect_async")

    def loop_start(self):
        self.calls.append("loop_start")


def test_broker_missing_at_start_keeps_retrying_and_announces_on_each_connect():
    pub = MQTTPublisher("h", 1883, "", "", "0.0.0")
    client = pub._client = NoBrokerClient()
    pub.connect()
    assert client.calls == ["connect_async", "loop_start"] and client.published == []
    for _ in range(2):                                                  # pierwsze i ponowne połączenie
        client.published.clear()
        client.on_connect(client, None, {}, 0)
        topics = [t for t, _, _ in client.published]
        assert ("heiko_predictive_control/availability", "online", True) in client.published
        assert any(t.startswith("homeassistant/") for t in topics)
    pub.publish_values({"attic_phase": "x"})
    assert by_slug(client)["attic_phase"] == "x"


def test_rejected_connection_publishes_nothing():
    pub = MQTTPublisher("h", 1883, "", "", "0.0.0")
    client = pub._client = NoBrokerClient()
    pub.connect()
    client.on_connect(client, None, {}, 5)
    pub.publish_values({"attic_phase": "x"})
    assert client.published == []


def test_missing_broker_and_lost_connection_leave_one_warning_per_outage(caplog):
    pub = MQTTPublisher("h", 1883, "", "", "0.0.0")
    client = pub._client = NoBrokerClient()
    pub.connect()
    for _ in range(3):                                                  # paho ponawia co 1–120 s
        client.on_connect_fail(client, None)
    assert [r.levelname for r in caplog.records] == ["WARNING"]
    client.on_connect(client, None, {}, 0)
    client.on_disconnect(client, None, 7)
    client.on_connect_fail(client, None)
    assert len(caplog.records) == 2
    client.on_connect(client, None, {}, 0)
    client.on_disconnect(client, None, 0)                               # zamknięcie na życzenie
    assert len(caplog.records) == 2


REMOVED = ("heiko_active_profile", "heiko_setpoint_komfort", "heiko_setpoint_ekonomia", "heiko_savings_today_komfort",
           "heiko_savings_today_ekonomia", "heiko_savings_shift_komfort", "heiko_savings_shift_ekonomia")


def test_discovery_clears_retained_topics_of_removed_entities():
    pub, client = make()
    pub._publish_discovery()
    for slug in REMOVED:
        assert (f"homeassistant/sensor/heiko_predictive_control/{slug}/config", "", True) in client.published
        assert (f"heiko_predictive_control/sensors/{slug}", "", True) in client.published
        assert [p for t, p, _ in client.published if slug in t] == ["", ""]
    topics = {t: p for t, p, _ in client.published}
    assert topics["homeassistant/binary_sensor/heiko_predictive_control/heiko_fuse/config"]
    assert topics["homeassistant/sensor/heiko_predictive_control/attic_active_profile/config"]


def test_removed_entities_are_not_published_anymore():
    pub, client = make()
    pub.publish_values(dict.fromkeys(REMOVED, 1.0))
    assert client.published == []
