# APC64 Libre — Foudre Audio
# Le script officiel de l'APC64 (Ableton Live 12) + un mode USER sur le bouton OFF des touch strips,
# comme le mode User de l'APC40 : en OFF, chaque strip pilote le réglage que tu lui as assigné ;
# en Device / Volume / Pan / Sends / Channel, les strips retrouvent leur rôle normal.
#
# Assigner : clique un réglage dans Ableton (il s'encadre), puis touche un strip libre
#            (SHIFT + toucher pour remplacer l'assignation d'un strip déjà pris).
# Désassigner : maintiens CLEAR et touche le strip.
# Les assignations sont enregistrées avec le projet Live.
from __future__ import absolute_import, print_function, unicode_literals
import Live
from ableton.v3.base import listens, listens_group, task
from ableton.v3.live import liveobj_valid
import APC64 as _official
from APC64 import APC64 as _OfficialAPC64, get_capabilities as _official_capabilities

STRIPS = 8
DATA_KEY = "apc64_libre_strips"
# Volume plafonné : strip en haut = 0 dB au lieu de +6 dB (mode Volume, Channel, assignation USER).
# Mets False pour retrouver la course d'origine jusqu'à +6 dB.
VOLUME_CAP = True
ZERO_DB = 0.85   # position du 0 dB sur un fader de volume d'Ableton


def get_capabilities():
    return _official_capabilities()


def create_instance(c_instance):
    # selon la version de Live, la spécification se passe à la création (Live 12 récent) ou est fixée dans la classe
    spec = getattr(_official, "Specification", None)
    if spec is not None:
        try:
            return APC64Libre(specification=spec, c_instance=c_instance)
        except TypeError:
            pass
    return APC64Libre(c_instance=c_instance)


# --- retrouver un réglage d'un projet à l'autre : chemin depuis la piste ---------------------
def _track_ref(song, track):
    if track == song.master_track:
        return ["master", 0]
    for i, t in enumerate(song.tracks):
        if t == track:
            return ["track", i]
    for i, t in enumerate(song.return_tracks):
        if t == track:
            return ["return", i]
    return None


def _track_from_ref(song, ref):
    kind, i = ref
    if kind == "master":
        return song.master_track
    tracks = song.tracks if kind == "track" else song.return_tracks
    return tracks[i] if 0 <= i < len(tracks) else None


def _index_of(seq, obj):
    for i, x in enumerate(seq):
        if x == obj:
            return i
    return -1


def parameter_path(song, parameter):
    """['track', 3, 'dev', 0, 'chain', 1, 'dev', 2, 'p', 5] ou ['track', 3, 'mix', 'volume']"""
    owner = parameter.canonical_parent
    if isinstance(owner, Live.MixerDevice.MixerDevice):
        track = owner.canonical_parent
        ref = _track_ref(song, track)
        if ref is None:
            return None
        if parameter == owner.volume:
            return ref + ["mix", "volume"]
        if parameter == owner.panning:
            return ref + ["mix", "pan"]
        k = _index_of(owner.sends, parameter)
        return ref + ["mix", "send", k] if k >= 0 else None
    if not isinstance(owner, Live.Device.Device):
        return None
    tail = ["p", _index_of(owner.parameters, parameter)]
    node = owner
    while True:
        parent = node.canonical_parent
        if isinstance(parent, Live.Track.Track):
            ref = _track_ref(song, parent)
            if ref is None:
                return None
            return ref + ["dev", _index_of(parent.devices, node)] + tail
        if isinstance(parent, Live.Chain.Chain):
            rack = parent.canonical_parent
            tail = ["chain", _index_of(rack.chains, parent), "dev", _index_of(parent.devices, node)] + tail
            node = rack
            continue
        return None


def parameter_from_path(song, path):
    try:
        track = _track_from_ref(song, path[:2])
        if track is None:
            return None
        rest = path[2:]
        if rest[0] == "mix":
            mixer = track.mixer_device
            if rest[1] == "volume":
                return mixer.volume
            if rest[1] == "pan":
                return mixer.panning
            sends = mixer.sends
            return sends[rest[2]] if rest[2] < len(sends) else None
        container = track
        device = None
        while rest:
            if rest[0] == "dev":
                device = container.devices[rest[1]]
                rest = rest[2:]
            elif rest[0] == "chain":
                container = device.chains[rest[1]]
                rest = rest[2:]
            elif rest[0] == "p":
                return device.parameters[rest[1]]
            else:
                return None
    except Exception:
        return None
    return None


# --- assignation robuste : chemin + noms (piste, appareil, réglage) -----------------------------
# Les chemins seuls (piste 3, appareil 0, réglage 5) glissent dès qu'on ajoute une piste ou un
# appareil avant : le strip se retrouve sur le réglage d'un autre plugin. On garde donc aussi les noms
# et on ne branche le strip que si le réglage trouvé porte toujours ces noms.
def _owner_track(parameter):
    node = parameter.canonical_parent
    while node is not None and not isinstance(node, Live.Track.Track):
        node = getattr(node, "canonical_parent", None)
    return node


def _owner_device_name(parameter):
    owner = parameter.canonical_parent
    if isinstance(owner, Live.MixerDevice.MixerDevice):
        return "mixer"
    return getattr(owner, "name", "")


def _strip_max(element):
    top = getattr(element, "_max_value", None)
    if top is None:
        top = getattr(element, "max_value", None)
        top = top() if callable(top) else top
    try:
        top = float(top)
    except Exception:
        top = 0.0
    if top > 127:
        top = min(top, 16383.0)   # 14 bits : 16383 au plus (16384 déborderait en 0 = LED éteinte)
    return top if top > 0 else 16383.0


def _track_colour(parameter):
    try:
        from APC64.colors import make_color_for_liveobj
        return make_color_for_liveobj(_owner_track(parameter)).midi_value
    except Exception:
        return 3   # blanc


def _is_volume(parameter):
    owner = parameter.canonical_parent
    return isinstance(owner, Live.MixerDevice.MixerDevice) and parameter == owner.volume


def make_entry(song, parameter):
    path = parameter_path(song, parameter)
    if path is None:
        return None
    track = _owner_track(parameter)
    return {"path": path, "track": track.name if track is not None else "",
            "device": _owner_device_name(parameter), "param": parameter.name}


def _entry_path(entry):
    return entry.get("path") if isinstance(entry, dict) else entry


def _matches(entry, parameter):
    if not isinstance(entry, dict):
        return True   # ancienne assignation (chemin seul)
    track = _owner_track(parameter)
    return (parameter.name == entry.get("param") and _owner_device_name(parameter) == entry.get("device")
            and (track.name if track is not None else "") == entry.get("track"))


def _all_tracks(song):
    return list(song.tracks) + list(song.return_tracks) + [song.master_track]


def _device_params(container):
    """tous les réglages des appareils d'une piste, racks compris"""
    for device in container.devices:
        for p in device.parameters:
            yield p
        for chain in getattr(device, "chains", []) or []:
            for p in _device_params(chain):
                yield p


def resolve_entry(song, entry):
    if not entry:
        return None
    parameter = parameter_from_path(song, _entry_path(entry))
    if liveobj_valid(parameter) and _matches(entry, parameter):
        return parameter
    if not isinstance(entry, dict):
        return None
    # la piste ou l'appareil a bougé : on le retrouve par son nom
    for track in _all_tracks(song):
        if track.name != entry.get("track"):
            continue
        if entry.get("device") == "mixer":
            path = _entry_path(entry)
            m = track.mixer_device
            if "volume" in path:
                return m.volume
            if "pan" in path:
                return m.panning
            k = path[-1] if path and isinstance(path[-1], int) else -1
            return m.sends[k] if 0 <= k < len(m.sends) else None
        for p in _device_params(track):
            if _matches(entry, p):
                return p
    return None   # introuvable : le strip reste libre plutôt que de piloter autre chose


def entry_label(entry):
    if isinstance(entry, dict):
        dev = entry.get("device")
        return "{} ({}{})".format(entry.get("param"), entry.get("track"), "" if dev == "mixer" else " / " + dev)
    return "ancienne assignation"


class APC64Libre(_OfficialAPC64):
    _user_paths = None
    _shift_held = False
    _clear_held = False

    def setup(self):
        super().setup()
        try:
            self._setup_volume_cap()
        except Exception as e:
            import traceback
            self._log("APC64 Libre : ERREUR plafond de volume : {}\n{}".format(e, traceback.format_exc()))
        # nos ajouts ne doivent jamais empêcher l'APC64 de démarrer : en cas d'erreur, script officiel seul
        try:
            self._setup_user_mode()
        except Exception as e:
            import traceback
            self._log("APC64 Libre : ERREUR au demarrage du mode USER : {}\n{}".format(e, traceback.format_exc()))
            self.show_message("APC64 Libre : mode USER indisponible (voir Log.txt)")

    # --- volume plafonné à 0 dB ------------------------------------------------------------------
    # Quand le script officiel branche un strip sur un volume, on le débranche et on pilote nous-mêmes :
    # strip en bas = -inf, strip en haut = 0 dB (même courbe qu'Ableton, sans les 6 dB du haut).
    # Les LED sont redessinées comme le fait le script officiel (touch_strip.py) :
    #   style CC 104 + n° et couleur CC 112 + n° (canal 1), position = pitch bend sur le canal du strip.
    def _setup_volume_cap(self):
        self._capped = [None] * STRIPS
        self._capped_led = [-1] * STRIPS
        self._fine_last = [None] * STRIPS
        self._style_burst = [0] * STRIPS
        if not VOLUME_CAP:
            return
        for i, strip in enumerate(self.elements.touch_strips_raw):
            if i >= STRIPS:
                break
            self._patch_strip(i, strip)
        self._on_strip_value.replace_subjects(self.elements.touch_strips_raw)
        self._tasks.add(task.loop(task.sequence(task.wait(0.05), task.run(self._refresh_capped_leds))))
        self._log("APC64 Libre : volume des strips plafonne a 0 dB")

    def _patch_strip(self, i, strip):
        original_connect = strip.connect_to
        original_release = strip.release_parameter

        def connect_to(parameter):
            if liveobj_valid(parameter) and _is_volume(parameter):
                # plafond posé AVANT le débranchement : le style « éteint » qu'envoie le script officiel devient « barre »
                self._capped[i] = parameter
                original_release()
                self._capped_led[i] = -1
                self._send_capped_led(i, strip)   # tout de suite : style, couleur, position
                self._style_burst[i] = 4
            else:
                self._capped[i] = None
                original_connect(parameter)

        def release_parameter():
            self._capped[i] = None
            original_release()

        strip.connect_to = connect_to
        strip.release_parameter = release_parameter

        # le script officiel éteint la LED d'un strip qui n'est branché sur rien : pour un volume plafonné, on la garde allumée
        original_style = getattr(strip, "_send_led_style_value", None)
        if original_style is not None:
            def send_led_style_value(value):
                original_style(1 if liveobj_valid(self._capped[i]) else value)
            strip._send_led_style_value = send_led_style_value

    @listens_group("value")
    def _on_strip_value(self, value, element):
        i = _index_of(self.elements.touch_strips_raw, element)
        if not (0 <= i < STRIPS):
            return
        parameter = self._capped[i]
        if not liveobj_valid(parameter):
            return
        shift = self._held(self.elements.shift_button, False)
        if shift:
            # SHIFT + strip = réglage fin, comme le script officiel (4 courses de strip pour tout le volume)
            last = self._fine_last[i]
            self._fine_last[i] = value
            if last is None:
                return
            target = parameter.value + (value - last) * ZERO_DB / 65536.0
        else:
            self._fine_last[i] = None
            target = max(0.0, min(1.0, value / _strip_max(element))) * ZERO_DB
        parameter.value = max(parameter.min, min(min(parameter.max, ZERO_DB), target))
        self._send_capped_led(i, element)

    def _raw(self, strip, message):
        # envoi direct, sans le cache d'Ableton qui saute un message identique au précédent
        try:
            self._send_midi(message, optimized=False)
        except Exception:
            strip.send_midi(message)

    def _send_capped_led(self, i, strip, style=False):
        parameter = self._capped[i]
        if not liveobj_valid(parameter):
            return
        top = int(_strip_max(strip))
        led = int(round(max(0.0, min(1.0, parameter.value / ZERO_DB)) * top))
        first = self._capped_led[i] < 0
        if not (first or style) and led == self._capped_led[i]:
            return
        try:
            ch = strip.message_channel()
            if first or style:
                self._raw(strip, (0xB0, 104 + ch, 1))   # style : barre (CC 104 + n° du strip, canal 1)
                self._raw(strip, (0xB0, 112 + ch, _track_colour(parameter)))   # couleur (CC 112 + n°)
            if top > 127:
                led = max(0, min(16383, led))
                self._raw(strip, (0xE0 | ch, led & 0x7F, (led >> 7) & 0x7F))
            else:
                strip.send_value(led, force=True)
            if first:
                self._log("APC64 Libre : LED strip {} canal {} max {} couleur {} position {}".format(i + 1, ch, top, _track_colour(parameter), led))
        except Exception as e:
            self._log("APC64 Libre : LED strip {} : {}".format(i + 1, e))
        self._capped_led[i] = led

    def _refresh_capped_leds(self):
        # suit le volume bougé à la souris ; style et couleur renvoyés toutes les 2 s (le script officiel peut les éteindre)
        self._led_tick = (getattr(self, "_led_tick", 0) + 1) % 40
        for i, strip in enumerate(self.elements.touch_strips_raw):
            if i < STRIPS:
                burst = self._style_burst[i] > 0
                if burst:
                    self._style_burst[i] -= 1
                self._send_capped_led(i, strip, style=burst or self._led_tick == 0)

    def _log(self, text):
        # journal d'Ableton (Log.txt) ; le framework v3 n'a plus log_message
        try:
            self._c_instance.log_message(text)
        except Exception:
            print(text)

    def _setup_user_mode(self):
        self._user_paths = [None] * STRIPS
        self._shift_held = False
        self._clear_held = False
        self._load_assignments()
        modes = self.component_map["Touch_Strip_Modes"]
        self._on_strip_mode_changed.subject = modes
        self._on_shift.subject = self.elements.shift_button
        self._on_clear.subject = self.elements.clear_button
        self._on_strip_touched.replace_subjects(self.elements.touch_elements_raw)
        self._on_selected_parameter.subject = self.song.view
        # pistes ajoutées / déplacées / renommées : on rebranche les strips sur les bons réglages
        self._on_tracks_changed.subject = self.song
        self._on_return_tracks_changed.subject = self.song
        self._on_selected_track_changed.subject = self.song.view
        self._on_strip_mode_changed(modes.selected_mode)
        self._log("APC64 Libre : pret ({} strips assignes)".format(sum(1 for p in self._user_paths if p)))

    @listens("tracks")
    def _on_tracks_changed(self):
        self._reconnect_later()

    @listens("return_tracks")
    def _on_return_tracks_changed(self):
        self._reconnect_later()

    @listens("selected_track")
    def _on_selected_track_changed(self):
        self._reconnect_later()

    def _reconnect_later(self):
        if self._user_paths and self._user_mode():
            self._tasks.add(task.sequence(task.wait(0.05), task.run(lambda: self._connect_user_strips(quiet=True))))

    # --- état des modes ---------------------------------------------------------------------
    def _user_mode(self):
        return self.component_map["Touch_Strip_Modes"].selected_mode == "off"

    @listens("selected_mode")
    def _on_strip_mode_changed(self, selected_mode):
        if selected_mode == "off":
            # après que le mode précédent a rendu les strips
            self._tasks.add(task.sequence(task.wait(0.05), task.run(self._connect_user_strips)))

    def _connect_user_strips(self, quiet=False):
        if not self._user_paths or not self._user_mode():
            return
        song = self.song
        parts = []
        for i, strip in enumerate(self.elements.touch_strips_raw):
            entry = self._user_paths[i]
            parameter = resolve_entry(song, entry) if entry else None
            if liveobj_valid(parameter):
                strip.connect_to(parameter)
                parts.append("{}:{}".format(i + 1, parameter.name))
            else:
                strip.release_parameter()
                try:
                    strip.send_midi((0xB0, 104 + strip.message_channel(), 0))   # LED éteinte : strip libre
                except Exception:
                    pass
                if entry:
                    parts.append("{}:introuvable".format(i + 1))
                    self._log("APC64 Libre : strip {} introuvable : {}".format(i + 1, entry_label(entry)))
        if not quiet:
            # les assignations du script n'apparaissent pas dans la liste MIDI d'Ableton : on les affiche ici
            self.show_message("APC64 Libre USER  " + ("  ".join(parts) if parts else "aucun strip assigné : clique un réglage puis touche un strip"))

    # --- assigner / désassigner -------------------------------------------------------------------
    @listens("value")
    def _on_shift(self, value):
        self._shift_held = value != 0
        if self._shift_held and self._user_paths and self._user_mode():
            self._connect_user_strips()   # SHIFT en mode USER : rappel des assignations dans la barre d'état

    @listens("value")
    def _on_clear(self, value):
        self._clear_held = value != 0

    def _held(self, element, flag):
        try:
            return flag or element.is_pressed()
        except Exception:
            return flag

    @listens("selected_parameter")
    def _on_selected_parameter(self):
        parameter = self.song.view.selected_parameter
        if self._user_mode() and liveobj_valid(parameter):
            self.show_message("APC64 Libre : « {} » choisi — touche un strip pour l'assigner".format(parameter.name))

    @listens_group("value")
    def _on_strip_touched(self, value, element):
        k = _index_of(self.elements.touch_elements_raw, element)
        if 0 <= k < STRIPS and getattr(self, "_fine_last", None):
            self._fine_last[k] = None   # nouveau toucher : le réglage fin repart d'ici
        if value == 0 or not self._user_paths or not self._user_mode():
            return
        i = _index_of(self.elements.touch_elements_raw, element)
        shift = self._held(self.elements.shift_button, self._shift_held)
        clear = self._held(self.elements.clear_button, self._clear_held)
        self._log("APC64 Libre : strip {} touche (shift={}, clear={})".format(i + 1, shift, clear))
        self._clear_held = clear
        # strip libre : un simple toucher assigne le réglage sélectionné ; strip déjà assigné : SHIFT pour changer
        if not (shift or clear or (0 <= i < STRIPS and self._user_paths[i] is None)):
            return
        if i < 0:
            return
        if self._clear_held:
            self._user_paths[i] = None
            self.show_message("APC64 Libre : strip {} libéré".format(i + 1))
        else:
            parameter = self.song.view.selected_parameter
            path = make_entry(self.song, parameter) if liveobj_valid(parameter) else None
            if path is None:
                self.show_message("APC64 Libre : clique d'abord un réglage dans Ableton (bouton d'un appareil Live, volume, pan ou envoi)")
                self._log("APC64 Libre : aucun reglage selectionne")
                return
            self._user_paths[i] = path
            self.show_message("APC64 Libre : strip {} = {}".format(i + 1, entry_label(path)))
            self._log("APC64 Libre : strip {} = {}".format(i + 1, entry_label(path)))
        self._save_assignments()
        self._connect_user_strips()

    # --- sauvegarde dans le projet Live -----------------------------------------------------------
    def _save_assignments(self):
        try:
            self.song.set_data(DATA_KEY, list(self._user_paths))
        except Exception:
            pass

    def _load_assignments(self):
        try:
            data = self.song.get_data(DATA_KEY, None)
            if data and len(data) == STRIPS:
                # les anciennes assignations (chemin seul) glissaient d'un réglage à l'autre : on les oublie
                self._user_paths = [dict(p) if isinstance(p, dict) else None for p in data]
        except Exception:
            pass
