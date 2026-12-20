// Public runtime entrypoint referenced by agent-manifest.json ("actions.module": "./site-actions.js").
// Delegates registration to the bundled TypeScript action definitions mounted by src/main.ts.
export function registerActions(actions) {
  const register = globalThis.__redoltStudioRegisterActions;
  if (typeof register !== "function") {
    throw new Error("Redolt Studio actions controller is not initialized yet.");
  }
  register(actions);
}
