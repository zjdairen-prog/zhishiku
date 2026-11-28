import { api } from './http';

export type MineruMode = 'local' | 'cloud' | 'selfhosted';

export interface MineruSettings {
  mode: MineruMode;
  api_key_set: boolean;
  api_key_hint: string | null;
  remote_url: string | null;
  tier: string;
}

export interface MineruSettingsUpdate {
  mode: MineruMode;
  api_key?: string;
  remote_url?: string | null;
  tier?: string;
}

export function getMineruSettings() {
  return api<MineruSettings>('/settings/mineru');
}

export function updateMineruSettings(payload: MineruSettingsUpdate) {
  return api<MineruSettings>('/settings/mineru', {
    method: 'PUT',
    body: JSON.stringify(payload),
  });
}
