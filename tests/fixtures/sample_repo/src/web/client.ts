import { validateToken } from "./token";

export async function fetchSession(userId: string) {
  return validateToken(userId);
}

export const clearSession = () => undefined;
