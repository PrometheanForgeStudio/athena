"use client"

import * as React from "react"
import { useTranslation } from "react-i18next"
import {
  ExternalLinkIcon,
  LockIcon,
  PencilIcon,
  PlusIcon,
  Trash2Icon,
} from "lucide-react"

import { api, errorMessage, type Schemas } from "@workspace/api-client"
import { Alert, AlertDescription } from "@workspace/ui/components/alert"
import { Button } from "@workspace/ui/components/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@workspace/ui/components/card"
import {
  Field,
  FieldContent,
  FieldError,
  FieldGroup,
} from "@workspace/ui/components/field"
import {
  Item,
  ItemActions,
  ItemContent,
  ItemDescription,
  ItemGroup,
  ItemTitle,
} from "@workspace/ui/components/item"

import {
  AddressDialog,
  type Subject,
} from "@/components/apps/public-address-dialog"
import type { Publishing } from "@/components/settings/cloudflare-settings"
import { addressSuffix } from "@/lib/publish-address"

type Row = {
  key: string
  title: string
  /** "" for none yet. */
  hostname: string
  /** It exists in Cloudflare. */
  live: boolean
  protected: boolean
  note?: string
  subject?: Subject
  remove?: () => Promise<{ data?: Publishing; error?: unknown }>
}

/** Every address on the domain: Athena's, the apps' and the ones added by hand. */
export function CloudflareAddressesCard({
  quick,
  publishing,
  onSaved,
  onReload,
}: {
  quick: boolean
  publishing: Publishing
  onSaved: (next: Publishing) => void
  onReload: () => Promise<void>
}) {
  const { t } = useTranslation("settings")
  const [subject, setSubject] = React.useState<Subject | null>(null)
  const [error, setError] = React.useState<string | null>(null)
  const [busy, setBusy] = React.useState(false)
  const ready = publishing.missing.length === 0
  // What Cloudflare has, asked again whenever the addresses change.
  const [checks, setChecks] = React.useState<Schemas["AddressCheckOut"][]>([])
  const [checkError, setCheckError] = React.useState<string | null>(null)
  React.useEffect(() => {
    void api.GET("/api/publish/check").then(({ data, error: err }) => {
      setChecks(data ?? [])
      setCheckError(data ? null : errorMessage(err))
    })
  }, [publishing])
  const missing = checks.filter((c) => !c.dns || !c.route)

  function status(hostname: string) {
    const check = checks.find((c) => c.hostname === hostname)
    if (!check) return null
    const ok = check.dns && check.route
    const key = ok
      ? "publish.inCloudflare"
      : check.dns
        ? "publish.noRoute"
        : check.route
          ? "publish.noRecord"
          : "publish.nothing"
    return (
      <span className={ok ? "block" : "block text-destructive"}>{t(key)}</span>
    )
  }

  async function run(call: Promise<{ data?: Publishing; error?: unknown }>) {
    setBusy(true)
    const { data, error: err } = await call
    setBusy(false)
    if (data) {
      setError(null)
      onSaved(data)
    } else {
      setError(errorMessage(err))
      // Part of it may have been done all the same.
      await onReload()
    }
  }

  const removeAthena = (hostname: string) => () =>
    api.DELETE("/api/publish/athena/{hostname}", {
      params: { path: { hostname } },
    })

  const published = publishing.apps.filter((a) => !a.target)
  const apps = [
    ...new Set([...publishing.app_names, ...published.map((a) => a.app)]),
  ].sort()

  // An address added by hand is called by the name typed for it, not where it leads.
  const suffix = addressSuffix(publishing.domain, publishing.base)
  const nameOf = (hostname: string) =>
    hostname.endsWith(suffix) ? hostname.slice(0, -suffix.length) : hostname

  const rows: Row[] = [
    {
      key: "athena",
      title: "Athena",
      hostname: publishing.athena_host,
      live: publishing.athena_url !== null,
      protected: publishing.athena_protected,
      note:
        publishing.athena_host && !publishing.athena_url
          ? t("publish.notCreated")
          : undefined,
      subject: { kind: "athena" },
      remove: publishing.athena_url
        ? removeAthena(publishing.athena_host)
        : undefined,
    },
    ...publishing.old_athena_urls.map((url): Row => {
      const hostname = new URL(url).hostname
      return {
        key: hostname,
        title: t("publish.oldAthena"),
        hostname,
        live: true,
        protected: false,
        remove: removeAthena(hostname),
      }
    }),
    ...apps.map((name): Row => {
      const entry = published.find((a) => a.app === name)
      return {
        key: `app:${name}`,
        title: name,
        hostname: entry?.hostname ?? "",
        live: !!entry,
        protected: entry?.protected ?? false,
        subject: { kind: "app", name },
        remove: entry
          ? () =>
              api.DELETE("/api/publish/apps/{name}", {
                params: { path: { name } },
              })
          : undefined,
      }
    }),
    ...publishing.apps
      .filter((a) => a.target)
      .map((a): Row => ({
        key: a.hostname,
        title: nameOf(a.hostname),
        hostname: a.hostname,
        live: true,
        protected: a.protected,
        subject: { kind: "mapping", hostname: a.hostname },
        remove: () =>
          api.DELETE("/api/publish/mappings/{hostname}", {
            params: { path: { hostname: a.hostname } },
          }),
      })),
  ]

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("publish.title")}</CardTitle>
        <CardDescription>{t("publish.description")}</CardDescription>
      </CardHeader>
      <CardContent>
        <FieldGroup>
          {ready ? null : (
            <Alert>
              <AlertDescription>
                {quick ? t("publish.quickMode") : t("publish.needDomain")}
              </AlertDescription>
            </Alert>
          )}
          <ItemGroup className="gap-2">
            {rows.map((row) => (
              <Item key={row.key} variant="outline" size="sm">
                <ItemContent className="min-w-0">
                  <ItemTitle className="break-all">
                    {row.title}
                    {row.live && row.protected ? (
                      <LockIcon
                        className="size-3.5 text-muted-foreground"
                        aria-label={t("publish.protected")}
                      />
                    ) : null}
                  </ItemTitle>
                  <ItemDescription className="line-clamp-none break-all">
                    {row.hostname ? (
                      <span className="font-mono">{row.hostname}</span>
                    ) : (
                      t("publish.notPublished")
                    )}
                    {row.live ? status(row.hostname) : null}
                    {row.note ? (
                      <span className="block text-destructive">{row.note}</span>
                    ) : null}
                  </ItemDescription>
                </ItemContent>
                <ItemActions>
                  {row.live ? (
                    <>
                      <Button
                        variant="ghost"
                        size="icon-sm"
                        aria-label={t("publish.visit", { name: row.hostname })}
                        render={
                          <a
                            href={`https://${row.hostname}`}
                            target="_blank"
                            rel="noreferrer"
                          />
                        }
                        nativeButton={false}
                      >
                        <ExternalLinkIcon />
                      </Button>
                      {row.subject ? (
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon-sm"
                          aria-label={t("publish.edit", { name: row.title })}
                          disabled={!ready}
                          onClick={() => setSubject(row.subject!)}
                        >
                          <PencilIcon />
                        </Button>
                      ) : null}
                    </>
                  ) : row.subject ? (
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={!ready}
                      onClick={() => setSubject(row.subject!)}
                    >
                      {t("publish.publish")}
                    </Button>
                  ) : null}
                  {row.remove ? (
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-sm"
                      aria-label={t("publish.removeApp", {
                        name: row.hostname,
                      })}
                      disabled={busy}
                      onClick={() => void run(row.remove!())}
                    >
                      <Trash2Icon />
                    </Button>
                  ) : null}
                </ItemActions>
              </Item>
            ))}
          </ItemGroup>
          {publishing.error || checkError || missing.length > 0 ? (
            <Field orientation="horizontal">
              <FieldContent>
                <FieldError>
                  {publishing.error ?? checkError ?? t("publish.repairHelp")}
                </FieldError>
              </FieldContent>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={busy}
                onClick={() => void run(api.POST("/api/publish/sync"))}
              >
                {missing.length > 0 ? t("publish.repair") : t("publish.retry")}
              </Button>
            </Field>
          ) : null}
          {error ? <FieldError>{error}</FieldError> : null}
          <Button
            type="button"
            variant="outline"
            className="self-start"
            disabled={!ready}
            onClick={() => setSubject({ kind: "mapping", hostname: null })}
          >
            <PlusIcon data-icon="inline-start" />
            {t("publish.addAddress")}
          </Button>
        </FieldGroup>
      </CardContent>
      <AddressDialog
        subject={subject}
        onClose={() => {
          setSubject(null)
          void onReload()
        }}
      />
    </Card>
  )
}
