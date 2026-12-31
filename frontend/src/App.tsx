import { useCallback, useEffect, useState } from "react";
import {
  Compass,
  LogIn,
  LogOut,
  MessageSquare,
  RefreshCw,
  SlidersHorizontal,
} from "lucide-react";
import {
  assessLocations,
  fetchDemoAssessment,
  fetchProfile,
  listLocations,
} from "./api/client";
import {
  createDemoAuthSession,
  isFirebaseConfigured,
  signInWithGoogle,
  signOutAccount,
  subscribeFirebaseAuth,
  type AuthSession,
} from "./auth/firebase";
import { ChatDrawer } from "./components/ChatDrawer";
import { LocationsPreferencesModal } from "./components/LocationsPreferencesModal";
import { VerdictCard } from "./components/VerdictCard";
import type {
  SailingLocation,
  SessionVerdict,
  UnitSystem,
  UserProfile,
} from "./types";

const UNIT_OPTIONS: { value: UnitSystem; label: string }[] = [
  { value: "traditional", label: "Traditional (kn)" },
  { value: "imperial", label: "Imperial (mph)" },
  { value: "metric", label: "Metric (km/h)" },
];

export function App() {
  const [authSession, setAuthSession] = useState<AuthSession | null>(null);
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [locations, setLocations] = useState<SailingLocation[]>([]);
  const [unitSystem, setUnitSystem] = useState<UnitSystem>("traditional");
  const [durationHours, setDurationHours] = useState<number>(4);
  const [startOffsetHours, setStartOffsetHours] = useState<number>(0);
  const [verdicts, setVerdicts] = useState<SessionVerdict[]>([]);
  const [loading, setLoading] = useState<boolean>(true);
  const [error, setError] = useState<string | null>(null);

  const [settingsOpen, setSettingsOpen] = useState(false);
  const [chatOpen, setChatOpen] = useState(false);
  const [chatPrompt, setChatPrompt] = useState<string | null>(null);

  useEffect(() => {
    const unsub = subscribeFirebaseAuth((session) => {
      if (session) setAuthSession(session);
    });
    return unsub;
  }, []);

  const loadData = useCallback(
    async (session: AuthSession | null, dur: number, offset: number, units: UnitSystem) => {
      setLoading(true);
      setError(null);
      try {
        if (!session) {
          const demo = await fetchDemoAssessment(units, dur, offset);
          setVerdicts(demo.verdicts);
          return;
        }
        const token = await session.getToken();
        const [prof, locs] = await Promise.all([fetchProfile(token), listLocations(token)]);
        setProfile(prof);
        setLocations(locs);
        if (locs.length === 0) {
          const demo = await fetchDemoAssessment(units, dur, offset);
          setVerdicts(demo.verdicts);
          return;
        }
        const startIso = new Date(Date.now() + offset * 3600 * 1000).toISOString();
        const batch = await assessLocations(token, {
          duration_hours: dur,
          unit_system: units,
          start_iso_utc: startIso,
        });
        setVerdicts(batch.verdicts);
      } catch (err) {
        setError(err instanceof Error ? err.message : "Failed to load sailing conditions.");
      } finally {
        setLoading(false);
      }
    },
    [],
  );

  useEffect(() => {
    void loadData(authSession, durationHours, startOffsetHours, unitSystem);
    // Note: unitSystem switches instantaneously client-side without re-fetching upstream APIs!
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [authSession, durationHours, startOffsetHours]);

  async function handleSignIn() {
    try {
      const session = await signInWithGoogle();
      setAuthSession(session);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign-in cancelled.");
    }
  }

  async function handleSignOut() {
    await signOutAccount();
    setAuthSession(null);
    setProfile(null);
    setLocations([]);
  }

  async function openSettings() {
    if (!authSession) {
      const demoSession = createDemoAuthSession();
      setAuthSession(demoSession);
      const token = await demoSession.getToken();
      const [prof, locs] = await Promise.all([fetchProfile(token), listLocations(token)]);
      setProfile(prof);
      setLocations(locs);
    }
    setSettingsOpen(true);
  }

  async function openChat(prompt?: string) {
    if (!authSession) {
      setAuthSession(createDemoAuthSession());
    }
    setChatPrompt(prompt ?? null);
    setChatOpen(true);
  }

  const activeTokenGetter = authSession?.getToken ?? createDemoAuthSession().getToken;
  const [cachedToken, setCachedToken] = useState("dev:demo-uk-sailor:UK Demo Skipper");
  useEffect(() => {
    void activeTokenGetter().then(setCachedToken);
  }, [activeTokenGetter]);

  return (
    <>
      <header className="topbar">
        <div className="topbar-inner">
          <div className="brand">
            <div className="brand-mark" aria-hidden="true">
              <Compass size={19} />
            </div>
            <div>
              <h1 className="brand-title">Should-I-Sail</h1>
              <p className="brand-sub">UK Coastal &amp; Inland Agentic Sailing Advisor</p>
            </div>
          </div>

          <div className="topbar-controls">
            <div className="segmented" role="group" aria-label="Unit system switcher">
              {UNIT_OPTIONS.map((opt) => (
                <button
                  key={opt.value}
                  id={`unit-btn-${opt.value}`}
                  type="button"
                  className={unitSystem === opt.value ? "active" : ""}
                  onClick={() => setUnitSystem(opt.value)}
                >
                  {opt.label}
                </button>
              ))}
            </div>

            <button
              type="button"
              id="open-settings-btn"
              className="btn"
              onClick={() => void openSettings()}
            >
              <SlidersHorizontal size={14} /> Venues &amp; Limits
            </button>

            <button
              type="button"
              id="open-chat-btn"
              className="btn btn-teal"
              onClick={() => void openChat()}
            >
              <MessageSquare size={14} /> Ask Skipper AI
            </button>

            {authSession ? (
              <button type="button" id="signout-btn" className="btn" onClick={() => void handleSignOut()}>
                <LogOut size={14} /> {authSession.displayName}
              </button>
            ) : (
              <button
                type="button"
                id="signin-btn"
                className="btn btn-primary"
                onClick={() => void handleSignIn()}
              >
                <LogIn size={14} />
                {isFirebaseConfigured() ? "Sign in with Google" : "Enter Demo Account"}
              </button>
            )}
          </div>
        </div>
      </header>

      <main className="container">
        {!authSession && (
          <div className="demo-banner">
            <span>
              <strong>UK Preview Mode:</strong> Showing synthetic 4-hour coastal (Cowes) &amp;
              inland (Rutland Water) assessments. Sign in to save your personal UK venues and ideal
              conditions in Cloud Firestore.
            </span>
            <button type="button" className="btn btn-primary" onClick={() => void handleSignIn()}>
              {isFirebaseConfigured() ? "Sign in with Google" : "Try Interactive Account"}
            </button>
          </div>
        )}

        <section className="session-bar">
          <div>
            <h2 className="session-heading">Sailing Session Outlook</h2>
            <p className="session-meta">
              Evaluating wind, gusts, air/sea temperature, sea state, and UKHO tides across the full{" "}
              <strong>{durationHours}-hour</strong> session window.
            </p>
          </div>

          <div className="session-actions">
            <label htmlFor="duration-select" className="metric-label">
              Session
            </label>
            <select
              id="duration-select"
              className="select-control"
              value={durationHours}
              onChange={(e) => setDurationHours(Number(e.target.value))}
            >
              <option value={2}>2 hours</option>
              <option value={4}>4 hours (default)</option>
              <option value={6}>6 hours</option>
              <option value={8}>8 hours</option>
            </select>

            <label htmlFor="start-offset-select" className="metric-label">
              Launch
            </label>
            <select
              id="start-offset-select"
              className="select-control"
              value={startOffsetHours}
              onChange={(e) => setStartOffsetHours(Number(e.target.value))}
            >
              <option value={0}>Now</option>
              <option value={4}>In +4h</option>
              <option value={12}>In +12h</option>
              <option value={24}>Tomorrow (+24h)</option>
            </select>

            <button
              type="button"
              id="refresh-btn"
              className="btn"
              disabled={loading}
              onClick={() => void loadData(authSession, durationHours, startOffsetHours, unitSystem)}
            >
              <RefreshCw size={14} /> Refresh
            </button>
          </div>
        </section>

        {error && (
          <div className="alert-item alert-hazard" style={{ marginBottom: 16 }}>
            <strong>Assessment Notice:</strong> {error}
          </div>
        )}

        {loading ? (
          <p className="session-meta">Loading UK marine, weather, and tidal predictions…</p>
        ) : (
          <section className="verdict-grid" aria-label="Sailing location verdicts">
            {verdicts.map((v) => (
              <VerdictCard
                key={v.location_id}
                verdict={v}
                unitSystem={unitSystem}
                onAskAgent={(prompt) => void openChat(prompt)}
              />
            ))}
          </section>
        )}
      </main>

      <footer className="site-footer">
        <div className="site-footer-inner">
          <span>
            <strong>Data Sources:</strong> Open-Meteo (UKMO UK 2 km, ECMWF, DWD, Copernicus Marine)
            &amp; UKHO ADMIRALTY UK Tidal API (24-hour locale cache).
          </span>
          <span>
            <strong>Safety Disclaimer:</strong> Advisory only — not for primary coastal navigation.
          </span>
        </div>
      </footer>

      {settingsOpen && profile && (
        <LocationsPreferencesModal
          token={cachedToken}
          profile={profile}
          locations={locations}
          onClose={() => setSettingsOpen(false)}
          onUpdated={(updatedProf, updatedLocs) => {
            setProfile(updatedProf);
            setLocations(updatedLocs);
            setUnitSystem(updatedProf.unit_system);
            setDurationHours(updatedProf.default_session_hours);
            void loadData(
              authSession,
              updatedProf.default_session_hours,
              startOffsetHours,
              updatedProf.unit_system,
            );
          }}
        />
      )}

      {chatOpen && (
        <ChatDrawer
          token={cachedToken}
          unitSystem={unitSystem}
          durationHours={durationHours}
          initialPrompt={chatPrompt}
          onClose={() => {
            setChatOpen(false);
            setChatPrompt(null);
          }}
          onProfileMutated={() => {
            void loadData(authSession, durationHours, startOffsetHours, unitSystem);
          }}
        />
      )}
    </>
  );
}
export default App;
