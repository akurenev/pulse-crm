import { api } from "./api";

interface FirebaseConfig {
  project_id: string;
  app_id: string;
  sender_id: string;
  api_key: string;
}

interface ServerConfig {
  enabled: boolean;
  firebase: FirebaseConfig | null;
}

interface NativeBridge {
  postMessage(data: string): void;
  onmessage: ((event: MessageEvent<string>) => void) | null;
}

interface NativeReply {
  id: string;
  state: "on" | "off" | "blocked" | "error";
  binding?: string;
  mailSubjectSupported?: boolean;
  token?: string;
  error?: "play_services" | "firebase" | "restart" | "unavailable";
}

type Command = "status" | "enable" | "sync" | "disable" | "removed" | "settings";
export type AndroidPushState = "on" | "off" | "blocked" | "disabled" | "paused" | "unavailable" | "play_services" | "firebase" | "restart" | "error";

export function isAndroidClient() {
  return navigator.userAgent.includes("PulseAndroid/");
}

function getBridge() {
  return (window as Window & { PulsePush?: NativeBridge }).PulsePush;
}

// Replies arrive on one WebMessageListener port, including while a system permission
// prompt is active. Never put a token, binding or Firebase credentials in query state.
const replies = new Map<string, (data: NativeReply) => void>();
function receive({ data }: MessageEvent<string>) {
  if (typeof data !== "string") return;
  try {
    const reply: NativeReply = JSON.parse(data);
    replies.get(reply.id)?.(reply);
  } catch { /* Ignore invalid or late replies. */ }
}

function request(action: Command, owner: string, options?: { firebase?: FirebaseConfig; binding?: string }): Promise<NativeReply> {
  const bridge = getBridge();
  if (!isAndroidClient() || !bridge) return Promise.reject(new Error("Android bridge unavailable"));
  const id = crypto.randomUUID();
  bridge.onmessage = receive;
  return new Promise((resolve, reject) => {
    const timeout = window.setTimeout(() => {
      replies.delete(id);
      reject(new Error("Android push timeout"));
    }, action === "enable" ? 120_000 : action === "sync" ? 30_000 : 4_000);
    replies.set(id, (result) => {
      window.clearTimeout(timeout);
      replies.delete(id);
      resolve(result);
    });
    try {
      bridge.postMessage(JSON.stringify({ id, action, owner, ...options }));
    } catch {
      window.clearTimeout(timeout);
      replies.delete(id);
      reject(new Error("Android push request failed"));
    }
  });
}

function publicState(reply: NativeReply): AndroidPushState {
  if (reply.state === "on" || reply.state === "off" || reply.state === "blocked") return reply.state;
  return reply.error ?? "error";
}

const subscriptions = "/push/android/subscriptions";

async function removeSubscription(owner: string, binding: string) {
  await api.delete(subscriptions, { binding });
  if (owner) await request("removed", owner, { binding });
}

export async function disableAndroidPush(owner = "", localOnly = false) {
  if (!isAndroidClient() || !getBridge()) return;
  const reply = await request("disable", owner);
  if (reply.state !== "off") throw new Error("Android push still enabled");
  if (reply.binding && !localOnly) await removeSubscription(owner, reply.binding);
}

export async function openAndroidSettings(owner: string) {
  await request("settings", owner);
}

// Read the current installation on each change instead of retaining a binding
// across sign-ins, token rotations or re-enabling notifications.
export async function androidMailSubjectBinding(owner: string): Promise<string | null> {
  const status = await request("status", owner);
  if (status.state !== "on") throw new Error("Android push inactive");
  if (status.mailSubjectSupported !== true) return null;
  if (typeof status.binding !== "string" || !/^[0-9a-f]{32}$/i.test(status.binding)) {
    throw new Error("Android push unavailable");
  }
  return status.binding;
}

export async function registerAndroidPush(owner: string, action: "sync" | "enable", signal: AbortSignal): Promise<AndroidPushState> {
  if (!getBridge()) return "unavailable";
  // Match the installation to the signed-in employee even when the provider is down.
  const status = await request("status", owner);
  signal.throwIfAborted();
  if (status.state === "error") return publicState(status);
  if (status.state === "off" && status.binding) {
    await removeSubscription(owner, status.binding);
    signal.throwIfAborted();
  }
  const config = await api.get<ServerConfig>("/push/android/config", { signal });
  signal.throwIfAborted();
  if (!config.enabled || !config.firebase) return status.state === "off" ? "disabled" : "paused";
  if (action === "sync" && status.state !== "on") return publicState(status);

  const result = await request(action, owner, { firebase: config.firebase });
  signal.throwIfAborted();
  if (result.state !== "on") return publicState(result);
  if (!result.token || !result.binding) return "error";
  try {
    await api.post<void>(subscriptions, { token: result.token, binding: result.binding });
    return "on";
  } catch {
    if (action === "enable" && !signal.aborted) {
      await disableAndroidPush(owner).catch(() => undefined);
    }
    return "error";
  }
}
