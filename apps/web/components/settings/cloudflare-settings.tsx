"use client"

import * as React from "react"

import { api, errorMessage, type Schemas } from "@workspace/api-client"
import { FieldError } from "@workspace/ui/components/field"
import { Skeleton } from "@workspace/ui/components/skeleton"

import { CloudflareAccessCard } from "@/components/settings/cloudflare-access-card"
import { CloudflareAddressesCard } from "@/components/settings/cloudflare-addresses-card"
import {
  CloudflareDomainCard,
  type ByHand,
} from "@/components/settings/cloudflare-domain-card"

export type Publishing = Schemas["PublishingOut"]

/**
 * Settings → Remote access with Cloudflare selected, below the connection: first the
 * domain and its tunnel, then the addresses on it.
 */
export function CloudflareSettings({
  quick,
  byHand,
  onTunnelChanged,
}: {
  /** A temporary trycloudflare.com address: no domain involved. */
  quick: boolean
  byHand: ByHand
  onTunnelChanged(): void
}) {
  const [publishing, setPublishing] = React.useState<Publishing | null>(null)
  const [error, setError] = React.useState<string | null>(null)

  const load = React.useCallback(async () => {
    const { data, error: err } = await api.GET("/api/publish")
    if (data) setPublishing(data)
    else setError(errorMessage(err))
  }, [])

  React.useEffect(() => {
    void load()
  }, [load])

  if (!publishing) {
    if (error) return <FieldError>{error}</FieldError>
    return quick ? null : <Skeleton className="h-40 w-full" />
  }
  const domain = quick ? null : (
    <CloudflareDomainCard
      publishing={publishing}
      byHand={byHand}
      onSaved={setPublishing}
      onSetUp={() => {
        void load()
        onTunnelChanged()
      }}
    />
  )
  // What still has to be set up comes first.
  const ready = publishing.missing.length === 0
  return (
    <>
      {ready ? null : domain}
      {/* Addresses made earlier stay manageable in quick mode. */}
      {!quick ||
      publishing.apps.length > 0 ||
      publishing.athena_url ||
      publishing.old_athena_urls.length > 0 ? (
        <CloudflareAddressesCard
          quick={quick}
          publishing={publishing}
          onSaved={setPublishing}
          onReload={load}
        />
      ) : null}
      {quick ? null : (
        <CloudflareAccessCard
          publishing={publishing}
          onSaved={setPublishing}
          onReload={load}
        />
      )}
      {ready ? domain : null}
    </>
  )
}
