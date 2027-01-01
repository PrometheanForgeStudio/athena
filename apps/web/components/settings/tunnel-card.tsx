"use client"

import * as React from "react"
import {
  AlertTriangleIcon,
  DownloadIcon,
  EyeIcon,
  EyeOffIcon,
  PlayIcon,
  RotateCcwIcon,
  SquareIcon,
} from "lucide-react"
import { Trans, useTranslation } from "react-i18next"

import { api, errorMessage, type Schemas } from "@workspace/api-client"
import { useHostPassword } from "@/components/host-password-provider"
import {
  Alert,
  AlertDescription,
  AlertTitle,
} from "@workspace/ui/components/alert"
import { Badge } from "@workspace/ui/components/badge"
import { Button } from "@workspace/ui/components/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardFooter,
  CardHeader,
  CardTitle,
} from "@workspace/ui/components/card"
import {
  Field,
  FieldContent,
  FieldDescription,
  FieldGroup,
  FieldLabel,
  FieldLegend,
  FieldSeparator,
  FieldSet,
} from "@workspace/ui/components/field"
import { Input } from "@workspace/ui/components/input"
import {
  RadioGroup,
  RadioGroupItem,
} from "@workspace/ui/components/radio-group"
import {
  InputGroup,
  InputGroupAddon,
  InputGroupButton,
  InputGroupInput,
} from "@workspace/ui/components/input-group"
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@workspace/ui/components/select"
import { Skeleton } from "@workspace/ui/components/skeleton"
import { Switch } from "@workspace/ui/components/switch"
import { toast } from "@workspace/ui/components/toast"

import { useAuth } from "@/components/auth-provider"
import {
  useCapabilities,
  useCapability,
} from "@/components/capabilities-provider"
import { JobDialog } from "@/components/job-dialog"
import { CloudflareSettings } from "@/components/settings/cloudflare-settings"
import { patchSystemSettings } from "@/components/settings/system-settings"
import { CopyField } from "@/components/settings/copy-field"
import { TunnelPortsCard } from "@/components/settings/tunnel-ports-card"
import { TunnelQr } from "@/components/tunnel/tunnel-qr"

type TunnelProvider = "cloudflare" | "tailscale" | "ngrok"
type SystemSettings = Schemas["SystemSettings"]
type TunnelStatus = Schemas["TunnelStatusResponse"]
type Job = Schemas["JobOut"]
type Config = Record<string, unknown>

const PROVIDER_LABELS: Record<TunnelProvider, string> = {
  cloudflare: "Cloudflare Tunnel",
  tailscale: "Tailscale Funnel",
  ngrok: "ngrok",
}

function SecretInput({
  id,
  label,
  value,
  onChange,
  disabled,
  placeholder,
}: {
  id: string
  label: string
  value: string
  onChange: (v: string) => void
  disabled?: boolean
  placeholder?: string
}) {
  const { t } = useTranslation("settings")
  const [show, setShow] = React.useState(false)
  return (
    <Field>
      <FieldLabel htmlFor={id}>{label}</FieldLabel>
      <InputGroup>
        <InputGroupInput
          id={id}
          type={show ? "text" : "password"}
          autoComplete="off"
          value={value}
          onChange={(e) => onChange(e.target.value)}
          disabled={disabled}
          placeholder={placeholder}
        />
        <InputGroupAddon align="inline-end">
          <InputGroupButton
            size="icon-xs"
            aria-label={
              show ? t("tunnel.hide", { label }) : t("tunnel.show", { label })
            }
            onClick={() => setShow(!show)}
          >
            {show ? <EyeOffIcon /> : <EyeIcon />}
          </InputGroupButton>
        </InputGroupAddon>
      </InputGroup>
    </Field>
  )
}

function TextField({
  id,
  label,
  value,
  onChange,
  disabled,
  placeholder,
  description,
}: {
  id: string
  label: string
  value: string
  onChange: (v: string) => void
  disabled?: boolean
  placeholder?: string
  description: string
}) {
  return (
    <Field>
      <FieldLabel htmlFor={id}>{label}</FieldLabel>
      <Input
        id={id}
        value={value}
        onChange={(e) => onChange(e.target.value)}
        disabled={disabled}
        placeholder={placeholder}
      />
      <FieldDescription>{description}</FieldDescription>
    </Field>
  )
}

function ProviderConfigForm({
  provider,
  config,
  secretsSet,
  onChange,
  onMode,
  disabled,
}: {
  provider: TunnelProvider
  config: Config
  /** Secret keys with a stored value. The server never sends secrets back. */
  secretsSet: string[]
  onChange: (config: Config) => void
  /** Cloudflare's temporary or fixed address: saved at once. */
  onMode: (quick: boolean) => void
  disabled: boolean
}) {
  const { t } = useTranslation("settings")
  const set = (key: string) => (value: unknown) =>
    onChange({ ...config, [key]: value })
  const str = (key: string) => (config[key] as string | undefined) ?? ""
  const secretPlaceholder = (key: string, empty: string) =>
    secretsSet.includes(key) ? t("tunnel.secretSaved") : empty

  if (provider === "cloudflare") {
    const quickTunnel = (config.quick_tunnel as boolean | undefined) ?? true
    return (
      <>
        <FieldSet>
          <FieldLegend variant="label">
            {t("tunnel.cloudflare.mode")}
          </FieldLegend>
          <RadioGroup
            value={quickTunnel ? "quick" : "domain"}
            onValueChange={(value) => onMode(value === "quick")}
            disabled={disabled}
          >
            {(["quick", "domain"] as const).map((mode) => (
              <Field key={mode} orientation="horizontal">
                <RadioGroupItem id={`cf-mode-${mode}`} value={mode} />
                <FieldContent>
                  <FieldLabel htmlFor={`cf-mode-${mode}`}>
                    {t(
                      mode === "quick"
                        ? "tunnel.cloudflare.quick"
                        : "tunnel.cloudflare.own"
                    )}
                  </FieldLabel>
                  <FieldDescription>
                    {t(
                      mode === "quick"
                        ? "tunnel.cloudflare.quickHelp"
                        : "tunnel.cloudflare.ownHelp"
                    )}
                  </FieldDescription>
                </FieldContent>
              </Field>
            ))}
          </RadioGroup>
        </FieldSet>
      </>
    )
  }

  if (provider === "tailscale") {
    return (
      <Field>
        <FieldLabel htmlFor="ts-tailnet">
          {t("tunnel.tailscale.tailnet")}
        </FieldLabel>
        <Input
          id="ts-tailnet"
          readOnly
          value={str("tailnet_name") || t("tunnel.tailscale.auto")}
        />
        <FieldDescription>
          <Trans
            i18nKey="tunnel.tailscale.help"
            ns="settings"
            components={{ code: <code /> }}
          />
        </FieldDescription>
      </Field>
    )
  }

  return (
    <>
      <SecretInput
        id="ngrok-auth-token"
        label={t("tunnel.ngrok.authToken")}
        value={str("auth_token")}
        onChange={set("auth_token")}
        disabled={disabled}
        placeholder={secretPlaceholder(
          "auth_token",
          t("tunnel.ngrok.authTokenPlaceholder")
        )}
      />
      <TextField
        id="ngrok-domain"
        label={t("tunnel.customDomain")}
        value={str("domain")}
        onChange={set("domain")}
        disabled={disabled}
        placeholder="athena.example.com"
        description={t("tunnel.ngrok.paidPlan")}
      />
      <TextField
        id="ngrok-subdomain"
        label={t("tunnel.ngrok.subdomain")}
        value={str("subdomain")}
        onChange={set("subdomain")}
        disabled={disabled}
        placeholder="my-athena"
        description={t("tunnel.ngrok.paidPlan")}
      />
      <Alert>
        <AlertTriangleIcon />
        <AlertTitle>{t("tunnel.ngrok.freeTitle")}</AlertTitle>
        <AlertDescription>{t("tunnel.ngrok.freeDescription")}</AlertDescription>
      </Alert>
    </>
  )
}

function StatusBadge({ status }: { status: TunnelStatus | null }) {
  const { t } = useTranslation("settings")
  if (!status) return <Skeleton className="h-5 w-20" />
  if (status.running) return <Badge>{t("tunnel.status.running")}</Badge>
  switch (status.capability_status) {
    case "stopped":
      return <Badge variant="secondary">{t("tunnel.status.stopped")}</Badge>
    case "not_installed":
      return (
        <Badge variant="destructive">{t("tunnel.status.notInstalled")}</Badge>
      )
    default:
      return <Badge variant="outline">{t("tunnel.status.notSetUp")}</Badge>
  }
}

const sameJson = (a: unknown, b: unknown) =>
  JSON.stringify(a) === JSON.stringify(b)

export function TunnelCard() {
  const { t } = useTranslation("settings")
  const { user } = useAuth()
  // Call each hook on every render: `a || b || c` skipped calls and broke
  // React's rules of hooks.
  const cloudflare = useCapability("tunnel.cloudflare")
  const tailscale = useCapability("tunnel.tailscale")
  const ngrok = useCapability("tunnel.ngrok")
  const hasTunnelCapability = Boolean(cloudflare || tailscale || ngrok)
  const { refresh: refreshCapabilities } = useCapabilities()
  // Set while an install job runs: when it ends, the app's capability list
  // (host capabilities, other pages) is re-read so the new tool shows there too.
  const installing = React.useRef(false)

  const [status, setStatus] = React.useState<TunnelStatus | null>(null)
  const [settings, setSettings] = React.useState<SystemSettings | null>(null)
  const [saving, setSaving] = React.useState(false)
  const { ask, remember, forget } = useHostPassword()
  const [job, setJob] = React.useState<Job | null>(null)
  // Typed fields stay a draft until Save: typing used to send a request per
  // keystroke and lock the field while each one ran.
  const [config, setConfig] = React.useState<Config>({})

  const loadDraft = React.useCallback((data: SystemSettings) => {
    setConfig(data.tunnel_config ?? {})
  }, [])

  const refreshStatus = React.useCallback(async () => {
    const statusRes = await api.GET("/api/tunnel/status")
    const settingsRes = await api.GET("/api/settings/system")
    if (statusRes.data) setStatus(statusRes.data)
    if (settingsRes.data) setSettings(settingsRes.data)
    // Deliberately not reloaded here: refresh (and job/auto-start triggers) must not
    // clobber unsaved drafts. Paths reload on mount and after a successful save.
  }, [])

  React.useEffect(() => {
    void api.GET("/api/settings/system").then(({ data }) => {
      if (!data) return
      setSettings(data)
      loadDraft(data)
    })
    void refreshStatus()
  }, [refreshStatus, loadDraft])

  if (!hasTunnelCapability) return null

  const canEdit = user.is_admin && !saving
  const provider = (settings?.tunnel_provider as TunnelProvider) ?? "cloudflare"
  const dirty =
    settings !== null && !sameJson(config, settings.tunnel_config ?? {})

  async function saveDraft() {
    const data = await save({ tunnel_config: config }, t("tunnel.saved"))
    if (data) loadDraft(data)
  }

  async function save(
    next: Partial<SystemSettings>,
    message: string
  ): Promise<SystemSettings | null> {
    if (!settings) return null
    setSaving(true)
    const { data, error } = await patchSystemSettings(next)
    setSaving(false)
    if (!data) {
      toast.add({
        type: "error",
        title: t("tunnel.saveFailed"),
        description: errorMessage(error),
      })
      return null
    }
    setSettings(data)
    toast.add({ type: "success", title: message })
    void refreshStatus()
    return data
  }

  async function runJob(
    request: Promise<{
      data?: { job_id?: string | null } | null
      error?: unknown
    }>,
    failure: string
  ) {
    const { data, error } = await request
    if (!data?.job_id) {
      installing.current = false
      toast.add({
        type: "error",
        title: failure,
        description: errorMessage(error),
      })
      return
    }
    const { data: jobData } = await api.GET("/api/jobs/{job_id}", {
      params: { path: { job_id: data.job_id } },
    })
    if (jobData) setJob(jobData)
  }

  async function changeAutoStart(enabled: boolean) {
    const failed = t("tunnel.serviceFailed")
    let password: string | null = null
    if (status?.service_needs_password) {
      password = await ask(t("tunnel.autoStart.label"))
      if (!password) return
    }
    const saved = await save(
      { tunnel_auto_start: enabled },
      enabled ? t("tunnel.autoStart.on") : t("tunnel.autoStart.off")
    )
    if (!saved) return
    await runJob(
      api
        .PUT("/api/tunnel/service", {
          params: {
            query: { enabled },
            header: password ? { "X-Host-Password": password } : {},
          },
        })
        .then((result) => {
          if (password) {
            if (result.data) remember(password)
            else forget()
          }
          // A refused password leaves the setting as it was.
          if (!result.data) void save({ tunnel_auto_start: !enabled }, failed)
          return result
        }),
      failed
    )
  }

  const quick = (settings?.tunnel_config?.quick_tunnel as boolean) ?? true
  // A fixed address can't start before its tunnel is made (or typed in).
  const needsTunnel =
    provider === "cloudflare" &&
    !quick &&
    !(
      settings?.tunnel_config?.tunnel_name &&
      settings.tunnel_secrets_set?.includes("api_token")
    )

  async function changeMode(next: boolean) {
    const data = await save(
      {
        tunnel_provider: provider,
        tunnel_config: {
          ...settings?.tunnel_config,
          quick_tunnel: next,
        },
      },
      t("tunnel.saved")
    )
    // Only the choice is saved: fields typed by hand stay a draft.
    if (data) setConfig((draft) => ({ ...draft, quick_tunnel: next }))
  }

  const running = status?.running ?? false
  const capabilityStatus = status?.capability_status ?? "missing"
  const needsInstall =
    capabilityStatus === "missing" || capabilityStatus === "not_installed"

  // Setting up the tunnel from the card below changes these settings.
  async function reload() {
    const { data } = await api.GET("/api/settings/system")
    if (data) {
      setSettings(data)
      loadDraft(data)
    }
    void refreshStatus()
  }

  return (
    <>
      <Card>
        <CardHeader>
          <CardTitle>{t("tunnel.title")}</CardTitle>
          <CardDescription>{t("tunnel.description")}</CardDescription>
        </CardHeader>
        <CardContent>
          {settings === null ? (
            <Skeleton className="h-12 w-full" />
          ) : (
            <FieldGroup>
              <Field orientation="horizontal">
                <FieldContent>
                  <FieldLabel htmlFor="tunnel-enabled">
                    {t("tunnel.label")}
                  </FieldLabel>
                  <FieldDescription>
                    {t("tunnel.help")}
                    {!user.is_admin && ` ${t("tunnel.adminOnly")}`}
                  </FieldDescription>
                </FieldContent>
                <Switch
                  id="tunnel-enabled"
                  checked={settings.tunnel_enabled}
                  disabled={!canEdit}
                  onCheckedChange={(checked) =>
                    void save(
                      // The provider shown is the one in use, before anyone picks it.
                      { tunnel_enabled: checked, tunnel_provider: provider },
                      checked ? t("tunnel.on") : t("tunnel.off")
                    )
                  }
                />
              </Field>

              {settings.tunnel_enabled && (
                <>
                  <Alert variant="destructive">
                    <AlertTriangleIcon />
                    <AlertTitle>{t("tunnel.exposed.title")}</AlertTitle>
                    <AlertDescription>
                      <Trans
                        i18nKey="tunnel.exposed.description"
                        ns="settings"
                        components={{
                          terminal: (
                            <a
                              className="underline"
                              href="/settings/system/#terminal-enabled"
                            />
                          ),
                          assistant: (
                            <a className="underline" href="/settings/ai/" />
                          ),
                        }}
                      />
                    </AlertDescription>
                  </Alert>
                  <FieldSeparator />
                  <Field orientation="horizontal">
                    <FieldContent>
                      <FieldLabel htmlFor="tunnel-provider">
                        {t("tunnel.provider")}
                      </FieldLabel>
                    </FieldContent>
                    <Select
                      items={[
                        {
                          value: "cloudflare",
                          label: PROVIDER_LABELS.cloudflare,
                        },
                        {
                          value: "tailscale",
                          label: PROVIDER_LABELS.tailscale,
                        },
                        { value: "ngrok", label: PROVIDER_LABELS.ngrok },
                      ]}
                      value={provider}
                      onValueChange={(value) =>
                        value &&
                        void save(
                          { tunnel_provider: value },
                          t("tunnel.using", {
                            name: PROVIDER_LABELS[value as TunnelProvider],
                          })
                        )
                      }
                      disabled={!canEdit}
                    >
                      <SelectTrigger id="tunnel-provider" className="w-48">
                        <SelectValue>
                          {(value: TunnelProvider) => PROVIDER_LABELS[value]}
                        </SelectValue>
                      </SelectTrigger>
                      <SelectContent>
                        {(Object.keys(PROVIDER_LABELS) as TunnelProvider[]).map(
                          (p) => (
                            <SelectItem key={p} value={p}>
                              {PROVIDER_LABELS[p]}
                            </SelectItem>
                          )
                        )}
                      </SelectContent>
                    </Select>
                  </Field>

                  <ProviderConfigForm
                    provider={provider}
                    config={config}
                    secretsSet={settings.tunnel_secrets_set ?? []}
                    onChange={setConfig}
                    onMode={(next) => void changeMode(next)}
                    disabled={!canEdit}
                  />

                  {dirty && (
                    <div className="flex justify-end gap-2">
                      <Button
                        variant="outline"
                        onClick={() => loadDraft(settings)}
                      >
                        {t("tunnel.discard")}
                      </Button>
                      <Button
                        onClick={() => void saveDraft()}
                        disabled={!canEdit}
                      >
                        {t("tunnel.saveChanges")}
                      </Button>
                    </div>
                  )}

                  <Field orientation="horizontal">
                    <FieldContent>
                      <FieldLabel htmlFor="tunnel-auto-start">
                        {t("tunnel.autoStart.label")}
                      </FieldLabel>
                      <FieldDescription>
                        {needsInstall
                          ? t("tunnel.autoStart.installFirst", {
                              name: PROVIDER_LABELS[provider],
                            })
                          : t("tunnel.autoStart.help")}
                      </FieldDescription>
                    </FieldContent>
                    <Switch
                      id="tunnel-auto-start"
                      // Nothing can start on boot before the tool is installed.
                      checked={
                        !needsInstall && (settings.tunnel_auto_start ?? true)
                      }
                      disabled={!canEdit || needsInstall}
                      onCheckedChange={(checked) =>
                        void changeAutoStart(checked)
                      }
                    />
                  </Field>

                  <FieldSeparator />

                  <div className="flex flex-col gap-3">
                    <div className="flex items-center gap-2 text-sm">
                      <span className="text-muted-foreground">
                        {t("tunnel.status.label")}
                      </span>
                      <StatusBadge status={status} />
                    </div>
                    {/* A fixed address is listed with the others, below. */}
                    {status?.public_url &&
                    (provider !== "cloudflare" || quick) ? (
                      <>
                        <CopyField
                          id="tunnel-url"
                          label={t("tunnel.publicAddress")}
                          value={status.public_url}
                        />
                        <TunnelQr value={status.public_url} />
                      </>
                    ) : null}
                    {status?.detail && (
                      <p className="text-sm text-muted-foreground">
                        {status.detail}
                      </p>
                    )}
                  </div>
                </>
              )}
            </FieldGroup>
          )}
        </CardContent>
        {settings?.tunnel_enabled && (
          <CardFooter className="flex flex-wrap gap-2">
            {needsInstall ? (
              <Button
                variant="outline"
                disabled={!canEdit}
                onClick={() => {
                  installing.current = true
                  void runJob(
                    api.POST("/api/tunnel/install", { body: { provider } }),
                    t("tunnel.installFailed")
                  )
                }}
              >
                <DownloadIcon data-icon="inline-start" />
                {t("tunnel.install", { name: PROVIDER_LABELS[provider] })}
              </Button>
            ) : running ? (
              <Button
                variant="destructive"
                disabled={!canEdit}
                onClick={() =>
                  void runJob(
                    api.POST("/api/tunnel/stop"),
                    t("tunnel.stopFailed")
                  )
                }
              >
                <SquareIcon data-icon="inline-start" />
                {t("tunnel.stop")}
              </Button>
            ) : (
              <Button
                disabled={!canEdit || dirty || needsTunnel}
                title={
                  dirty
                    ? t("tunnel.saveFirst")
                    : needsTunnel
                      ? t("tunnel.cloudflare.createFirst")
                      : undefined
                }
                onClick={() =>
                  void runJob(
                    api.POST("/api/tunnel/start"),
                    t("tunnel.startFailed")
                  )
                }
              >
                <PlayIcon data-icon="inline-start" />
                {t("tunnel.start")}
              </Button>
            )}
            <Button variant="ghost" onClick={() => void refreshStatus()}>
              <RotateCcwIcon data-icon="inline-start" />
              {t("tunnel.refresh")}
            </Button>
          </CardFooter>
        )}
        <JobDialog
          job={job}
          onClose={() => setJob(null)}
          onFinished={() => {
            if (installing.current) {
              installing.current = false
              void refreshCapabilities()
            }
            void refreshStatus()
          }}
        />
      </Card>
      {/* Its ports are on the Tailscale address. */}
      {settings && provider === "tailscale" ? <TunnelPortsCard /> : null}
      {user.is_admin &&
        settings?.tunnel_enabled &&
        provider === "cloudflare" &&
        !needsInstall && (
          <CloudflareSettings
            quick={quick}
            byHand={{
              host: (settings.tunnel_config?.domain as string) ?? "",
              tokenSet:
                settings.tunnel_secrets_set?.includes("api_token") ?? false,
              save: async (next) => {
                const data = await save(
                  {
                    tunnel_provider: provider,
                    tunnel_config: { ...settings.tunnel_config, ...next },
                  },
                  t("tunnel.saved")
                )
                if (data) loadDraft(data)
                return data !== null
              },
            }}
            onTunnelChanged={() => void reload()}
          />
        )}
    </>
  )
}
