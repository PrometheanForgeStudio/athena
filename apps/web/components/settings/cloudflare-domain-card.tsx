"use client"

import * as React from "react"
import { ChevronRightIcon } from "lucide-react"
import { useTranslation } from "react-i18next"

import { api, errorMessage, type Schemas } from "@workspace/api-client"
import { Button } from "@workspace/ui/components/button"
import {
  Card,
  CardAction,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@workspace/ui/components/card"
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@workspace/ui/components/collapsible"
import {
  Field,
  FieldDescription,
  FieldError,
  FieldGroup,
  FieldLabel,
  FieldSeparator,
} from "@workspace/ui/components/field"
import { Input } from "@workspace/ui/components/input"
import {
  RadioGroup,
  RadioGroupItem,
} from "@workspace/ui/components/radio-group"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@workspace/ui/components/select"
import { toast } from "@workspace/ui/components/toast"

import { JobDialog } from "@/components/job-dialog"
import type { Publishing } from "@/components/settings/cloudflare-settings"
import { addressSuffix } from "@/lib/publish-address"

/** A tunnel the admin made in Cloudflare's dashboard, stored as typed. */
export type ByHand = {
  /** Athena's address, as stored. */
  host: string
  tokenSet: boolean
  save(config: Record<string, string>): Promise<boolean>
}

type Job = Schemas["JobOut"]

/** The API token and domain, then the tunnel that serves them. */
export function CloudflareDomainCard({
  publishing,
  byHand,
  onSaved,
  onSetUp,
}: {
  publishing: Publishing
  byHand: ByHand
  onSaved: (next: Publishing) => void
  onSetUp: () => void
}) {
  const { t } = useTranslation("settings")
  const [domain, setDomain] = React.useState(publishing.domain)
  const [base, setBase] = React.useState(publishing.base)
  const [token, setToken] = React.useState("")
  const [name, setName] = React.useState(publishing.tunnel_name || "athena")
  const [tunnels, setTunnels] = React.useState<string[]>([])
  const [existing, setExisting] = React.useState(!!publishing.tunnel_name)
  const [open, setOpen] = React.useState(
    publishing.missing.length > 0 || publishing.athena_url === null
  )
  const [zones, setZones] = React.useState<string[]>([])
  const [zonesError, setZonesError] = React.useState<string | null>(null)
  const [error, setError] = React.useState<string | null>(null)
  const [busy, setBusy] = React.useState(false)
  const [job, setJob] = React.useState<Job | null>(null)
  const [runToken, setRunToken] = React.useState("")
  const [host, setHost] = React.useState(byHand.host)
  // "Create tunnel" changes what's stored: a stale field would save the old address back.
  const stored = `${publishing.tunnel_name} ${byHand.host}`
  const [seen, setSeen] = React.useState(stored)
  if (seen !== stored) {
    setSeen(stored)
    setName(publishing.tunnel_name || "athena")
    setHost(byHand.host)
  }

  React.useEffect(() => {
    if (!publishing.token_set) return
    void api.GET("/api/publish/zones").then(({ data, error: err }) => {
      if (data) setZones(data)
      setZonesError(data ? null : errorMessage(err))
    })
  }, [publishing.token_set, publishing.domain])

  React.useEffect(() => {
    if (!publishing.token_set || !publishing.domain) return
    void api.GET("/api/publish/tunnels").then(({ data, error: err }) => {
      if (data) setTunnels(data)
      else setError(errorMessage(err))
    })
  }, [publishing.token_set, publishing.domain, publishing.tunnel_name])

  const dirty =
    token !== "" || domain !== publishing.domain || base !== publishing.base

  const suffix = domain ? addressSuffix(domain, base) : ""

  async function save(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    const { data, error: err } = await api.PUT("/api/publish", {
      body: { domain, base, api_token: token || null },
    })
    setBusy(false)
    if (!data) {
      setError(errorMessage(err))
      return
    }
    setError(null)
    setToken("")
    // As the server stored them, so nothing looks unsaved.
    setDomain(data.domain)
    setBase(data.base)
    onSaved(data)
    toast.add({ type: "success", title: t("publish.saved") })
  }

  async function saveByHand(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    const saved = await byHand.save({
      tunnel_name: name,
      domain: host.trim(),
      // Left empty, the stored one is kept.
      ...(runToken ? { api_token: runToken } : {}),
    })
    setBusy(false)
    if (!saved) return
    setRunToken("")
    onSetUp()
  }

  async function createTunnel() {
    setBusy(true)
    const { data, error: err } = await api.POST("/api/publish/tunnel", {
      body: { name, existing },
    })
    setBusy(false)
    if (!data) {
      setError(errorMessage(err))
      return
    }
    setError(null)
    setJob(data)
  }

  return (
    <Card>
      <Collapsible open={open} onOpenChange={setOpen} className="contents">
        <CardHeader>
          <CardTitle>{t("publish.domainTitle")}</CardTitle>
          <CardDescription>
            {publishing.domain && publishing.tunnel_name
              ? t("publish.summary", {
                  domain: publishing.domain,
                  tunnel: publishing.tunnel_name,
                })
              : t("publish.domainDescription")}
          </CardDescription>
          <CardAction>
            <CollapsibleTrigger render={<Button variant="outline" size="sm" />}>
              {open ? t("publish.hideSetup") : t("publish.change")}
            </CollapsibleTrigger>
          </CardAction>
        </CardHeader>
        <CollapsibleContent>
          <CardContent>
            <form onSubmit={save}>
              <FieldGroup>
                <Field>
                  <FieldLabel htmlFor="publish-token">
                    {t("publish.token")}
                  </FieldLabel>
                  <Input
                    id="publish-token"
                    type="password"
                    value={token}
                    placeholder={
                      publishing.token_set ? t("publish.tokenSet") : ""
                    }
                    autoComplete="off"
                    onChange={(e) => setToken(e.target.value)}
                  />
                  <FieldDescription>{t("publish.tokenHelp")}</FieldDescription>
                </Field>
                <Field>
                  <FieldLabel htmlFor="publish-domain">
                    {t("publish.domain")}
                  </FieldLabel>
                  <Select
                    items={[...new Set([...zones, domain])]
                      .filter(Boolean)
                      .map((zone) => ({ value: zone, label: zone }))}
                    value={domain || null}
                    onValueChange={(value) => value && setDomain(value)}
                    disabled={!publishing.token_set}
                  >
                    <SelectTrigger id="publish-domain" className="w-full">
                      <SelectValue placeholder={t("publish.pickDomain")} />
                    </SelectTrigger>
                    <SelectContent>
                      {zones.map((zone) => (
                        <SelectItem key={zone} value={zone}>
                          {zone}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                  {publishing.token_set ? null : (
                    <FieldDescription>
                      {t("publish.tokenFirst")}
                    </FieldDescription>
                  )}
                  {zonesError ? <FieldError>{zonesError}</FieldError> : null}
                </Field>
                <Field>
                  <FieldLabel htmlFor="publish-base">
                    {t("publish.base")}
                  </FieldLabel>
                  <Input
                    id="publish-base"
                    value={base}
                    placeholder="home"
                    autoComplete="off"
                    onChange={(e) => setBase(e.target.value.toLowerCase())}
                  />
                  <FieldDescription>
                    {suffix
                      ? t("publish.baseHelp", {
                          athena: `athena${suffix}`,
                          app: `app${suffix}`,
                        })
                      : null}
                  </FieldDescription>
                </Field>
                {error ? <FieldError>{error}</FieldError> : null}
                <Button
                  type="submit"
                  disabled={busy || !dirty}
                  className="self-start"
                >
                  {t("publish.save")}
                </Button>

                <FieldSeparator />

                <RadioGroup
                  aria-label={t("publish.tunnel")}
                  value={existing ? "existing" : "new"}
                  onValueChange={(value) => {
                    setExisting(value === "existing")
                    setName(
                      value === "existing"
                        ? publishing.tunnel_name || (tunnels[0] ?? "")
                        : "athena"
                    )
                  }}
                >
                  {(["new", "existing"] as const).map((mode) => (
                    <Field key={mode} orientation="horizontal">
                      <RadioGroupItem id={`tunnel-${mode}`} value={mode} />
                      <FieldLabel htmlFor={`tunnel-${mode}`}>
                        {t(
                          mode === "new"
                            ? "publish.tunnelNew"
                            : "publish.tunnelExisting"
                        )}
                      </FieldLabel>
                    </Field>
                  ))}
                </RadioGroup>
                <Field>
                  <FieldLabel htmlFor="publish-tunnel">
                    {t("publish.tunnelName")}
                  </FieldLabel>
                  {existing ? (
                    <Select
                      items={[...new Set([...tunnels, name])]
                        .filter(Boolean)
                        .map((tunnel) => ({ value: tunnel, label: tunnel }))}
                      value={name || null}
                      onValueChange={(value) => value && setName(value)}
                    >
                      <SelectTrigger id="publish-tunnel" className="w-full">
                        <SelectValue placeholder={t("publish.pickTunnel")} />
                      </SelectTrigger>
                      <SelectContent>
                        {tunnels.map((tunnel) => (
                          <SelectItem key={tunnel} value={tunnel}>
                            {tunnel}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                  ) : (
                    <Input
                      id="publish-tunnel"
                      value={name}
                      autoComplete="off"
                      onChange={(e) => setName(e.target.value)}
                    />
                  )}
                  <FieldDescription>
                    {existing
                      ? t("publish.existingHelp")
                      : t("publish.createHelp")}
                  </FieldDescription>
                </Field>
                <Button
                  type="button"
                  variant={publishing.athena_url ? "outline" : "default"}
                  className="self-start"
                  disabled={
                    busy ||
                    dirty ||
                    !name ||
                    !publishing.domain ||
                    !publishing.token_set
                  }
                  onClick={() => void createTunnel()}
                >
                  {existing ? t("publish.useTunnel") : t("publish.create")}
                </Button>
              </FieldGroup>
              <JobDialog
                job={job}
                onClose={() => setJob(null)}
                onFinished={onSetUp}
              />
            </form>
            {publishing.token_set ? null : (
              <Collapsible className="pt-4">
                <CollapsibleTrigger render={<Button variant="ghost" />}>
                  <ChevronRightIcon data-icon="inline-start" />
                  {t("tunnel.cloudflare.byHand")}
                </CollapsibleTrigger>
                <CollapsibleContent>
                  <form onSubmit={saveByHand} className="pt-4">
                    <FieldGroup>
                      <FieldDescription>
                        {t("tunnel.cloudflare.byHandHelp")}
                      </FieldDescription>
                      <Field>
                        <FieldLabel htmlFor="cf-run-token">
                          {t("tunnel.cloudflare.apiToken")}
                        </FieldLabel>
                        <Input
                          id="cf-run-token"
                          type="password"
                          value={runToken}
                          placeholder={
                            byHand.tokenSet
                              ? t("tunnel.secretSaved")
                              : t("tunnel.cloudflare.apiTokenPlaceholder")
                          }
                          autoComplete="off"
                          onChange={(e) => setRunToken(e.target.value)}
                        />
                      </Field>
                      <Field>
                        <FieldLabel htmlFor="cf-host">
                          {t("publish.athenaAt")}
                        </FieldLabel>
                        <Input
                          id="cf-host"
                          value={host}
                          placeholder="athena.example.com"
                          autoComplete="off"
                          onChange={(e) => setHost(e.target.value)}
                        />
                        <FieldDescription>
                          {t("tunnel.cloudflare.domainHelp")}
                        </FieldDescription>
                      </Field>
                      <Button
                        type="submit"
                        variant="outline"
                        className="self-start"
                        disabled={busy || !name}
                      >
                        {t("tunnel.saveChanges")}
                      </Button>
                    </FieldGroup>
                  </form>
                </CollapsibleContent>
              </Collapsible>
            )}
          </CardContent>
        </CollapsibleContent>
      </Collapsible>
    </Card>
  )
}
