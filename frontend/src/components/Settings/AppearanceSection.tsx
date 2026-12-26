import { useId } from "react";
import { useTheme } from "../../context/ThemeContext";
import { THEMES, type ThemeMode } from "../../lib/themes";

const GROUPS: { mode: ThemeMode; label: string }[] = [
  { mode: "light", label: "Light" },
  { mode: "dark", label: "Dark" },
];

/** Pick the colour theme for this device. Each theme is a radio with a
 * swatch of its own background, text and accent, so the choice is visible
 * before it is made. The choice applies at once and is kept in this
 * browser; the button at the foot of the sidebar switches between the last
 * light and the last dark theme picked here. */
export function AppearanceSection() {
  const { themeId, setThemeId } = useTheme();
  const name = useId();

  return (
    <section className="settings-section">
      <h2>Appearance</h2>
      <p className="empty-hint">The colours Cerebrum uses on this device.</p>
      {GROUPS.map((group) => (
        <fieldset key={group.mode} className="theme-group">
          <legend>{group.label}</legend>
          <div className="theme-grid">
            {THEMES.filter((theme) => theme.mode === group.mode).map((theme) => (
              <label key={theme.id} className="theme-option">
                <input
                  type="radio"
                  name={name}
                  value={theme.id}
                  checked={themeId === theme.id}
                  onChange={() => setThemeId(theme.id)}
                />
                <span
                  className="theme-swatch"
                  aria-hidden="true"
                  style={{ background: theme.preview.bg, color: theme.preview.text }}
                >
                  Aa
                  <span
                    className="theme-swatch-accent"
                    style={{ background: theme.preview.accent }}
                  />
                </span>
                <span className="theme-option-text">
                  <span className="theme-option-name">{theme.label}</span>
                  <span className="theme-option-description">{theme.description}</span>
                </span>
              </label>
            ))}
          </div>
        </fieldset>
      ))}
    </section>
  );
}
