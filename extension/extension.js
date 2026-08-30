// Fusion Keyboard RGB - GNOME Shell Quick Settings extension
// Adds a tile with on/off toggle, brightness slider, and profile menu.
// Reads profiles from /var/lib/fusion-kbd/profiles.json and applies them
// via the privileged helper through pkexec.

import GObject from 'gi://GObject';
import Gio from 'gi://Gio';
import GLib from 'gi://GLib';
import St from 'gi://St';

import {QuickSettings, QuickSettingsMenu, QuickToggle, QuickSlider}
    from 'resource:///org/gnome/shell/ui/quickSettings.js';
import * as Main from 'resource:///org/gnome/shell/ui/main.js';
import {Extension} from 'resource:///org/gnome/shell/extensions/extension.js';
import {PopupMenuItem} from 'resource:///org/gnome/shell/ui/popupMenu.js';

const HELPER = '/usr/local/bin/fusion-kbd-helper';
const PROFILES = '/var/lib/fusion-kbd/profiles.json';

function runHelper(args) {
    try {
        const proc = Gio.Subprocess.new(
            ['pkexec', HELPER, ...args],
            Gio.SubprocessFlags.STDOUT_SILENCE | Gio.SubprocessFlags.STDERR_SILENCE
        );
        proc.wait_async(null, null);
    } catch (e) {
        logError(e, 'fusion-kbd: failed to run helper');
    }
}

function readProfiles() {
    try {
        const file = Gio.File.new_for_path(PROFILES);
        const [ok, contents] = file.load_contents(null);
        if (!ok) return {active: null, profiles: {}};
        const decoder = new TextDecoder('utf-8');
        return JSON.parse(decoder.decode(contents));
    } catch (e) {
        return {active: null, profiles: {}};
    }
}

const FusionToggle = GObject.registerClass(
class FusionToggle extends QuickToggle {
    _init() {
        super._init({
            title: 'Keyboard RGB',
            iconName: 'input-keyboard-symbolic',
            toggleMode: true,
        });

        this._isOn = true;

        this.connect('clicked', () => {
            if (this.checked) {
                // turn on -> apply active profile
                runHelper(['apply-active']);
            } else {
                runHelper(['off']);
            }
        });

        // Build the profile menu
        this.menu.setHeader('input-keyboard-symbolic', 'Keyboard RGB', 'Profiles');
        this._profileItems = [];
        this._rebuildMenu();
    }

    _rebuildMenu() {
        this._profileItems.forEach(i => i.destroy());
        this._profileItems = [];

        const data = readProfiles();
        const profs = data.profiles || {};
        const active = data.active;

        for (const name of Object.keys(profs)) {
            const item = new PopupMenuItem(name);
            if (name === active)
                item.setOrnament(1); // dot
            item.connect('activate', () => {
                runHelper(['apply-profile', name]);
                this.checked = true;
                this._rebuildMenu();
            });
            this.menu.addMenuItem(item);
            this._profileItems.push(item);
        }
    }
});

const FusionBrightnessSlider = GObject.registerClass(
class FusionBrightnessSlider extends QuickSlider {
    _init() {
        super._init({iconName: 'display-brightness-symbolic'});
        this.slider.value = 1.0; // 0..1 maps to 0..50
        this._timeout = null;

        this.slider.connect('notify::value', () => {
            // debounce: only fire after the user stops dragging
            if (this._timeout) GLib.source_remove(this._timeout);
            this._timeout = GLib.timeout_add(GLib.PRIORITY_DEFAULT, 250, () => {
                this._apply();
                this._timeout = null;
                return GLib.SOURCE_REMOVE;
            });
        });
    }

    _apply() {
        const data = readProfiles();
        const active = data.active;
        const profs = data.profiles || {};
        if (!active || !profs[active]) return;

        const p = profs[active];
        const brightness = Math.round(this.slider.value * 50);

        // Re-apply the active profile with adjusted brightness.
        // For preset types we can pass brightness directly; for hex types
        // brightness is baked into the payload, so we just re-apply (the
        // helper reads stored brightness). Simplest: bump brightness in the
        // preset path only.
        if (p.type === 'preset') {
            runHelper(['preset',
                String(p.mode ?? 1),
                String(p.color ?? 7),
                String(brightness),
                String(p.speed ?? 5)]);
        }
    }
});

const FusionIndicator = GObject.registerClass(
class FusionIndicator extends QuickSettings {
    _init() {
        super._init();
        this._toggle = new FusionToggle();
        this._slider = new FusionBrightnessSlider();
        this.quickSettingsItems.push(this._toggle);
        this.quickSettingsItems.push(this._slider);
    }
});

export default class FusionKbdExtension extends Extension {
    enable() {
        this._indicator = new FusionIndicator();
        Main.panel.statusArea.quickSettings.addExternalIndicator(this._indicator);
    }

    disable() {
        if (this._indicator) {
            this._indicator.quickSettingsItems.forEach(i => i.destroy());
            this._indicator.destroy();
            this._indicator = null;
        }
    }
}
