import { validateToken } from "./token";
import "./setup";

export async function fetchSession(userId: string) {
  return validateToken(userId);
}

export const clearSession = () => undefined;

export class SessionClient {
  async refresh(
    userId: string,
  ): Promise<boolean> {
    return validateToken(userId);
  }
}
