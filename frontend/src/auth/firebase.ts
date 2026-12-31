import { initializeApp, type FirebaseApp } from "firebase/app";
import {
  getAuth,
  GoogleAuthProvider,
  onAuthStateChanged,
  signInWithPopup,
  signOut,
  type Auth,
  type User,
} from "firebase/auth";

export interface AuthSession {
  uid: string;
  displayName: string;
  mode: "firebase" | "demo";
  getToken: () => Promise<string>;
}

const firebaseConfig = {
  apiKey: import.meta.env.VITE_FIREBASE_API_KEY as string | undefined,
  authDomain: import.meta.env.VITE_FIREBASE_AUTH_DOMAIN as string | undefined,
  projectId: import.meta.env.VITE_FIREBASE_PROJECT_ID as string | undefined,
  appId: import.meta.env.VITE_FIREBASE_APP_ID as string | undefined,
};

export function isFirebaseConfigured(): boolean {
  return Boolean(
    firebaseConfig.apiKey &&
      !firebaseConfig.apiKey.startsWith("replace-with-") &&
      firebaseConfig.projectId &&
      !firebaseConfig.projectId.startsWith("your-"),
  );
}

let app: FirebaseApp | null = null;
let auth: Auth | null = null;

function ensureAuth(): Auth | null {
  if (!isFirebaseConfigured()) return null;
  if (!app) {
    app = initializeApp(firebaseConfig);
    auth = getAuth(app);
  }
  return auth;
}

export function subscribeFirebaseAuth(
  callback: (session: AuthSession | null) => void,
): () => void {
  const instance = ensureAuth();
  if (!instance) {
    return () => undefined;
  }
  return onAuthStateChanged(instance, (user: User | null) => {
    if (!user) {
      callback(null);
      return;
    }
    callback({
      uid: user.uid,
      displayName: user.displayName || "UK Sailor",
      mode: "firebase",
      getToken: () => user.getIdToken(),
    });
  });
}

export async function signInWithGoogle(): Promise<AuthSession> {
  const instance = ensureAuth();
  if (!instance) {
    // Graceful local sandbox login when Firebase web keys are not provisioned locally
    return createDemoAuthSession();
  }
  const provider = new GoogleAuthProvider();
  const result = await signInWithPopup(instance, provider);
  return {
    uid: result.user.uid,
    displayName: result.user.displayName || "UK Sailor",
    mode: "firebase",
    getToken: () => result.user.getIdToken(),
  };
}

export async function signOutAccount(): Promise<void> {
  const instance = ensureAuth();
  if (instance) {
    await signOut(instance);
  }
}

export function createDemoAuthSession(): AuthSession {
  return {
    uid: "demo-uk-sailor",
    displayName: "UK Demo Skipper",
    mode: "demo",
    getToken: async () => "dev:demo-uk-sailor:UK Demo Skipper",
  };
}
