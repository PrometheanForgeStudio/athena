/** What follows an app's name in its public address (the server's `Settings.host`). */
export function addressSuffix(domain: string, base: string) {
  return base ? `-${base}.${domain}` : `.${domain}`
}
