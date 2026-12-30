import { queryOptions } from "@tanstack/react-query";

import { api, remoteEnabled } from "./api";

export interface Release {
  version_name: string;
  version_code: number;
  size_bytes: number;
  sha256: string;
  published_at: string;
  download_path: string;
}

export const releaseEndpoint = "/android/release";
export const downloadPath = /^\/api\/v1\/android\/download\/[A-Za-z0-9_-]{43}\/Pulse-CRM\.apk$/;

export function releaseOptions(workspaceId?: string) {
  return queryOptions({
    queryKey: ["android-release", workspaceId],
    queryFn: ({ signal }) => api.get<Release | null>(releaseEndpoint, { signal }),
    enabled: remoteEnabled && !!workspaceId,
    gcTime: 0,
    staleTime: 0,
    retry: false,
    refetchOnWindowFocus: true,
  });
}

// Builds 1.0–1.3 only advertised versionName. New builds report Android's versionCode.
export function installedBuild(agent: string) {
  const version = agent.match(/(?:^|\s)PulseAndroid\/(\S+)/)?.[1];
  if (!version) return null;
  const code = agent.match(/(?:^|\s)PulseBuild\/(\d+)(?:\s|$)/)?.[1];
  if (code) return Number(code);
  return /^1\.[0-3]$/.test(version) ? Number(version.slice(2)) + 1 : null;
}
