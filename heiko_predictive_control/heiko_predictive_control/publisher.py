"""MQTT discovery — urządzenie + kilka sensorów diagnostycznych.
Wzorzec jak w fuel_tracker/pv_roi_tracker: paho loop_start(), availability
topic z LWT, discovery retained."""
from __future__ import annotations

import json
import logging
from typing import NamedTuple, Optional

import paho.mqtt.client as mqtt

logger = logging.getLogger(__name__)

_DEVICE_ID = "heiko_predictive_control"
_AVAIL_TOPIC = "heiko_predictive_control/availability"
_STATE_PREFIX = "heiko_predictive_control/sensors"
_DISC_PREFIX = "homeassistant"


class _Sensor(NamedTuple):
    slug: str
    name: str
    unit: Optional[str]
    device_class: Optional[str]
    icon: Optional[str]
    is_binary: bool = False
    attributes: bool = False        # dodatkowy temat JSON z atrybutami (json_attributes_topic)


_SENSORS: list[_Sensor] = [
    _Sensor("heiko_write_enabled", "Heiko: sterowanie aktywne", None, None,
            "mdi:radiator", is_binary=True),
    _Sensor("attic_write_enabled", "AC poddasze: sterowanie aktywne", None, None,
            "mdi:air-conditioner", is_binary=True),
    _Sensor("attic_active_profile", "AC poddasze: aktywny profil", None, None, "mdi:tune"),
    _Sensor("heiko_model_k_loss", "Heiko: model — strata cieplna c (uczona)", "1/h", None,
            "mdi:chart-line"),
    _Sensor("heiko_model_k_gain", "Heiko: model — zysk g (uczony)", "°C/h/kW", None,
            "mdi:chart-line"),
    _Sensor("heiko_model_tau", "Heiko: model — stała czasowa wylewki", "h", None,
            "mdi:timer-sand"),
    _Sensor("heiko_model_rmse", "Heiko: model — błąd prognozy 6 h", "°C", None,
            "mdi:target"),
    _Sensor("heiko_model_source", "Heiko: model — źródło parametrów", None, None,
            "mdi:database-cog"),
    _Sensor("heiko_min_room", "Heiko: najzimniejszy pokój stref dziennych", "°C",
            "temperature", "mdi:thermometer-low"),
    _Sensor("heiko_fuse", "Heiko: bezpiecznik pokoi aktywny", None, None,
            "mdi:shield-alert", is_binary=True),
    _Sensor("heiko_water_setpoint", "Heiko: cel wody wg pompy", "°C", "temperature",
            "mdi:water-thermometer"),
    _Sensor("heiko_reduced_state", "Heiko: ograniczona nastawa (wnioskowana)", None, None,
            "mdi:clock-time-four-outline"),
    _Sensor("heiko_peak_share", "Heiko: udział energii w szczycie, 7 dni", "%", None,
            "mdi:chart-donut"),
    _Sensor("heiko_peak_share_baseline", "Heiko: udział w szczycie z zimy, ta sama pogoda", "%", None,
            "mdi:chart-donut-variant"),
    _Sensor("attic_target_komfort", "AC poddasze: cel symulowany (Komfort)", "°C",
            "temperature", "mdi:thermometer"),
    _Sensor("attic_target_ekonomia", "AC poddasze: cel symulowany (Ekonomia)", "°C",
            "temperature", "mdi:thermometer"),
    _Sensor("attic_phase", "AC poddasze: faza", None, None, "mdi:state-machine"),
    _Sensor("attic_owned", "AC poddasze: przejęte przez add-on", None, None,
            "mdi:robot", is_binary=True),
    _Sensor("attic_offset", "AC poddasze: offset nastawy (uczony)", "°C", None,
            "mdi:thermometer-plus"),
    _Sensor("attic_heat_rate", "AC poddasze: tempo dogrzewania (uczone)", "°C/h", None,
            "mdi:speedometer"),
    _Sensor("attic_ac_setpoint_cmd", "AC poddasze: ostatnia nastawa zlecona", "°C",
            "temperature", "mdi:thermometer-auto"),
    _Sensor("attic_planned_start", "AC poddasze: planowany start dogrzewania", None,
            "timestamp", "mdi:clock-start"),
    _Sensor("attic_energy_today", "AC poddasze: energia dziś", "kWh", "energy",
            "mdi:lightning-bolt"),
    _Sensor("attic_cost_today", "AC poddasze: koszt dziś", "PLN", "monetary",
            "mdi:cash"),
    _Sensor("attic_last_cycle_ts", "AC poddasze: ostatni cykl", None, "timestamp",
            "mdi:heart-pulse"),
    _Sensor("dhw_eta_end", "CWU: koniec grzania (szac.)", None, "timestamp",
            "mdi:water-boiler-alert", attributes=True),
    _Sensor("last_cycle_ts", "Ostatni cykl", None, "timestamp", "mdi:clock-outline"),
]


# Usunięte sensory: pusty retained na temat konfiguracji i stanu kasuje encję z rejestru HA.
_REMOVED = ("heiko_active_profile", "heiko_setpoint_komfort", "heiko_setpoint_ekonomia",
            "heiko_savings_today_komfort", "heiko_savings_today_ekonomia",
            "heiko_savings_shift_komfort", "heiko_savings_shift_ekonomia")

# Sensory, których wartość może zniknąć (np. koniec okna pracy). Samo pominięcie
# publikacji zostawiłoby stary retained stan, więc wysyłamy „None” — HA MQTT
# traktuje ten ładunek jako brak wartości (unknown).
_CLEAR_WHEN_NONE = frozenset({"attic_planned_start", "attic_ac_setpoint_cmd",
                              "heiko_peak_share", "heiko_peak_share_baseline", "dhw_eta_end"})


class MQTTPublisher:
    def __init__(self, host: str, port: int, user: str, password: str,
                 version: str) -> None:
        self._client = mqtt.Client(client_id=_DEVICE_ID)
        if user:
            self._client.username_pw_set(user, password)
        self._client.will_set(_AVAIL_TOPIC, payload="offline", retain=True)
        self._host, self._port = host, port
        self._version = version
        self._connected = False
        self._outage_logged = False

    def connect(self) -> None:
        """Łączy w tle: bez brokera przy starcie paho ponawia samo, a ogłoszenie idzie z `_on_connect`."""
        try:
            self._client.on_connect = self._on_connect
            self._client.on_connect_fail = lambda client, userdata: self._log_outage("broker nie odpowiada")
            self._client.on_disconnect = self._on_disconnect
            self._client.connect_async(self._host, self._port, keepalive=60)
            self._client.loop_start()
        except Exception:
            logger.exception("Połączenie MQTT nieudane")

    def _log_outage(self, why: str) -> None:
        """Jedno ostrzeżenie na przerwę: paho ponawia co 1–120 s i samo niczego nie loguje."""
        if not self._outage_logged:
            self._outage_logged = True
            logger.warning("Brak połączenia MQTT z %s:%s (%s) — ponawiam w tle", self._host, self._port, why)

    def _on_disconnect(self, client, userdata, rc) -> None:
        if rc != 0:
            self._log_outage(f"połączenie zerwane, kod {rc}")

    def _on_connect(self, client, userdata, flags, rc) -> None:
        """Także po ponownym połączeniu (broker mógł stracić retained, a LWT ustawił „offline”)."""
        if rc != 0:
            logger.warning("Połączenie MQTT odrzucone przez brokera (kod %s)", rc)
            return
        try:
            self._connected, self._outage_logged = True, False
            self._client.publish(_AVAIL_TOPIC, "online", retain=True)
            self._publish_discovery()
        except Exception:                                   # wyjątek zabiłby wątek sieciowy paho
            logger.exception("Ogłoszenie MQTT po połączeniu nieudane")

    def _publish_discovery(self) -> None:
        device = {
            "identifiers": [_DEVICE_ID],
            "name": "Heiko Predictive Control",
            "manufacturer": "miczu71",
            "model": "heiko-predictive-control",
            "sw_version": self._version,
        }
        for slug in _REMOVED:
            self._client.publish(f"{_DISC_PREFIX}/sensor/{_DEVICE_ID}/{slug}/config", "", retain=True)
            self._client.publish(f"{_STATE_PREFIX}/{slug}", "", retain=True)
        for s in _SENSORS:
            domain = "binary_sensor" if s.is_binary else "sensor"
            topic = f"{_DISC_PREFIX}/{domain}/{_DEVICE_ID}/{s.slug}/config"
            payload = {
                "name": s.name,
                "unique_id": f"{_DEVICE_ID}_{s.slug}",
                "state_topic": f"{_STATE_PREFIX}/{s.slug}",
                "availability_topic": _AVAIL_TOPIC,
                "device": device,
                "icon": s.icon,
            }
            if s.unit:
                payload["unit_of_measurement"] = s.unit
            if s.device_class:
                payload["device_class"] = s.device_class
            if s.attributes:
                payload["json_attributes_topic"] = f"{_STATE_PREFIX}/{s.slug}/attributes"
            if s.is_binary:
                payload["payload_on"] = "on"
                payload["payload_off"] = "off"
            self._client.publish(topic, json.dumps(payload), retain=True)

    def publish_values(self, values: dict[str, object]) -> None:
        if not self._connected:
            return
        for s in _SENSORS:
            if s.slug not in values:
                continue
            value = values[s.slug]
            if value is None:
                if s.slug not in _CLEAR_WHEN_NONE:
                    continue
                value = "None"
            if s.is_binary:
                value = "on" if value else "off"
            self._client.publish(f"{_STATE_PREFIX}/{s.slug}", str(value), retain=True)

    def publish_attributes(self, slug: str, attrs: dict) -> None:
        """Atrybuty sensora z `attributes=True` (retained JSON)."""
        if self._connected:
            self._client.publish(f"{_STATE_PREFIX}/{slug}/attributes", json.dumps(attrs, default=str), retain=True)
