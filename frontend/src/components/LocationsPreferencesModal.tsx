import { useEffect, useState } from "react";
import { MapPin, Plus, Search, Trash2, X } from "lucide-react";
import {
  createLocation,
  deleteLocation,
  searchUkLocations,
  updateProfile,
} from "../api/client";
import type {
  IdealConditions,
  LocaleSearchResult,
  SailingLocation,
  TidePreference,
  UnitSystem,
  UserProfile,
} from "../types";

interface Props {
  token: string;
  profile: UserProfile;
  locations: SailingLocation[];
  onClose: () => void;
  onUpdated: (profile: UserProfile, locations: SailingLocation[]) => void;
}

export function LocationsPreferencesModal({
  token,
  profile,
  locations,
  onClose,
  onUpdated,
}: Props) {
  const [query, setQuery] = useState("");
  const [candidates, setCandidates] = useState<LocaleSearchResult[]>([]);
  const [savedLocations, setSavedLocations] = useState<SailingLocation[]>(locations);
  const [unitSystem, setUnitSystem] = useState<UnitSystem>(profile.unit_system);
  const [defaultHours, setDefaultHours] = useState<number>(profile.default_session_hours);
  const [cond, setCond] = useState<IdealConditions>(profile.ideal_conditions);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    searchUkLocations(query)
      .then((res) => {
        if (active) setCandidates(res);
      })
      .catch(() => {
        if (active) setCandidates([]);
      });
    return () => {
      active = false;
    };
  }, [query]);

  async function handleAddVenue(candidate: LocaleSearchResult) {
    setError(null);
    try {
      const created = await createLocation(token, {
        name: candidate.name,
        latitude: candidate.latitude,
        longitude: candidate.longitude,
        is_coastal: candidate.estimated_coastal,
      });
      setSavedLocations((prev) => [...prev, created]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not add UK venue.");
    }
  }

  async function handleRemoveVenue(id: string) {
    setError(null);
    try {
      await deleteLocation(token, id);
      setSavedLocations((prev) => prev.filter((l) => l.id !== id));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not delete venue.");
    }
  }

  async function handleSaveProfile() {
    setSaving(true);
    setError(null);
    try {
      const updated = await updateProfile(token, {
        unit_system: unitSystem,
        default_session_hours: defaultHours,
        ideal_conditions: cond,
      });
      onUpdated(updated, savedLocations);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to save preferences.");
    } finally {
      setSaving(false);
    }
  }

  return (
    <div className="overlay overlay-center" role="dialog" aria-modal="true">
      <div className="modal">
        <div className="panel-header">
          <h2 className="panel-title">UK Sailing Venues &amp; Ideal Conditions</h2>
          <button type="button" className="btn" id="close-settings-btn" onClick={onClose}>
            <X size={16} />
          </button>
        </div>

        <div className="panel-body">
          {error && <div className="alert-item alert-hazard">{error}</div>}

          <section>
            <h3 style={{ margin: "0 0 8px", fontSize: "0.92rem" }}>
              Your Favourite UK Locations ({savedLocations.length})
            </h3>
            <div className="venue-list">
              {savedLocations.map((loc) => (
                <div key={loc.id} className="venue-row">
                  <div>
                    <strong>{loc.name}</strong>{" "}
                    <span className="tag">{loc.is_coastal ? "Coastal" : "Inland"}</span>
                    {loc.nearest_station_name && (
                      <span className="venue-sub">
                        UKHO Station: {loc.nearest_station_name} ({loc.station_distance_km} km)
                      </span>
                    )}
                  </div>
                  <button
                    type="button"
                    className="btn btn-danger"
                    onClick={() => handleRemoveVenue(loc.id)}
                  >
                    <Trash2 size={14} />
                  </button>
                </div>
              ))}
              {savedLocations.length === 0 && (
                <p className="session-meta">Add one or more UK coastal or inland venues below.</p>
              )}
            </div>
          </section>

          <section>
            <h3 style={{ margin: "0 0 8px", fontSize: "0.92rem" }}>
              Add UK Coastal or Inland Venue (V1 Scope: GB)
            </h3>
            <div style={{ display: "flex", gap: 8, marginBottom: 10 }}>
              <input
                id="uk-venue-search-input"
                className="text-input"
                placeholder="Search UK harbour, bay, or reservoir (e.g. Cowes, Poole, Rutland)..."
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
              <span className="btn" style={{ pointerEvents: "none" }}>
                <Search size={14} />
              </span>
            </div>
            <div className="venue-list" style={{ maxHeight: 165, overflowY: "auto" }}>
              {candidates.map((cand) => (
                <div key={`${cand.name}-${cand.latitude}`} className="venue-row">
                  <div style={{ fontSize: "0.84rem" }}>
                    <MapPin size={13} style={{ marginRight: 5, verticalAlign: "middle" }} />
                    <strong>{cand.name}</strong> · {cand.region}{" "}
                    <span className="tag">{cand.estimated_coastal ? "Coastal" : "Inland"}</span>
                  </div>
                  <button
                    type="button"
                    className="btn btn-primary"
                    onClick={() => handleAddVenue(cand)}
                  >
                    <Plus size={14} /> Add
                  </button>
                </div>
              ))}
            </div>
          </section>

          <section>
            <h3 style={{ margin: "0 0 10px", fontSize: "0.92rem" }}>
              Ideal Sailing Conditions (Stored in Canonical kn / °C / m)
            </h3>
            <div className="form-grid">
              <label className="field">
                Unit Preset
                <select
                  className="select-control"
                  value={unitSystem}
                  onChange={(e) => setUnitSystem(e.target.value as UnitSystem)}
                >
                  <option value="traditional">Traditional (kn, °C, m, nm)</option>
                  <option value="imperial">Imperial (mph, °F, ft, mi)</option>
                  <option value="metric">Metric (km/h, °C, m, km)</option>
                </select>
              </label>

              <label className="field">
                Default Session Length (hours)
                <input
                  type="number"
                  min={1}
                  max={12}
                  className="text-input"
                  value={defaultHours}
                  onChange={(e) => setDefaultHours(Number(e.target.value))}
                />
              </label>

              <label className="field">
                Min Ideal Wind (kn)
                <input
                  type="number"
                  min={0}
                  max={35}
                  className="text-input"
                  value={cond.min_wind_kn}
                  onChange={(e) => setCond({ ...cond, min_wind_kn: Number(e.target.value) })}
                />
              </label>

              <label className="field">
                Max Ideal Wind (kn)
                <input
                  type="number"
                  min={4}
                  max={45}
                  className="text-input"
                  value={cond.max_wind_kn}
                  onChange={(e) => setCond({ ...cond, max_wind_kn: Number(e.target.value) })}
                />
              </label>

              <label className="field">
                Hard Max Wind (kn)
                <input
                  type="number"
                  min={6}
                  max={55}
                  className="text-input"
                  value={cond.hard_max_wind_kn}
                  onChange={(e) => setCond({ ...cond, hard_max_wind_kn: Number(e.target.value) })}
                />
              </label>

              <label className="field">
                Hard Max Gusts (kn)
                <input
                  type="number"
                  min={8}
                  max={65}
                  className="text-input"
                  value={cond.hard_max_gust_kn}
                  onChange={(e) => setCond({ ...cond, hard_max_gust_kn: Number(e.target.value) })}
                />
              </label>

              <label className="field">
                Min Air Temp (°C)
                <input
                  type="number"
                  min={-5}
                  max={30}
                  className="text-input"
                  value={cond.min_air_temp_c}
                  onChange={(e) => setCond({ ...cond, min_air_temp_c: Number(e.target.value) })}
                />
              </label>

              <label className="field">
                Max Wave Height (m, coastal)
                <input
                  type="number"
                  step={0.1}
                  min={0.2}
                  max={5.0}
                  className="text-input"
                  value={cond.max_wave_height_m}
                  onChange={(e) => setCond({ ...cond, max_wave_height_m: Number(e.target.value) })}
                />
              </label>

              <label className="field">
                Coastal Tide Preference
                <select
                  className="select-control"
                  value={cond.tide_preference}
                  onChange={(e) =>
                    setCond({ ...cond, tide_preference: e.target.value as TidePreference })
                  }
                >
                  <option value="any">Any tide state</option>
                  <option value="rising_flood">Rising (Flood)</option>
                  <option value="falling_ebb">Falling (Ebb)</option>
                  <option value="around_high_water">Around High Water</option>
                  <option value="avoid_low_water">Avoid Low Water</option>
                </select>
              </label>

              <label className="field">
                Min Tide Clearance (m CD, optional)
                <input
                  type="number"
                  step={0.2}
                  min={0}
                  max={10}
                  placeholder="Any"
                  className="text-input"
                  value={cond.min_tide_height_m ?? ""}
                  onChange={(e) =>
                    setCond({
                      ...cond,
                      min_tide_height_m: e.target.value ? Number(e.target.value) : null,
                    })
                  }
                />
              </label>
            </div>
          </section>
        </div>

        <div className="chat-form" style={{ justifyContent: "flex-end" }}>
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            id="save-preferences-btn"
            className="btn btn-primary"
            disabled={saving}
            onClick={handleSaveProfile}
          >
            {saving ? "Saving..." : "Save Profile & Venues"}
          </button>
        </div>
      </div>
    </div>
  );
}
