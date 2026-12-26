"use client"

import * as React from "react"
import { useTranslation } from "react-i18next"
import { ExternalLinkIcon, LockIcon, Trash2Icon } from "lucide-react"

import { api, errorMessage } from "@workspace/api-client"
import { Alert, AlertDescription } from "@workspace/ui/components/alert"
import { Button } from "@workspace/ui/components/button"
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@workspace/ui/components/card"
import { Checkbox } from "@workspace/ui/components/checkbox"
import {
  Field,
  FieldContent,
  FieldDescription,
  FieldError,
  FieldGroup,
  FieldLabel,
  FieldLegend,
  FieldSeparator,
  FieldSet,
} from "@workspace/ui/components/field"
import { Input } from "@workspace/ui/components/input"
import {
  InputGroup,
  InputGroupAddon,
  InputGroupInput,
  InputGroupText,
} from "@workspace/ui/components/input-group"
import {
  Item,
  ItemActions,
  ItemContent,
  ItemDescription,
  ItemGroup,
  ItemTitle,
} from "@workspace/ui/components/item"
import { Switch } from "@workspace/ui/components/switch"
import { toast } from "@workspace/ui/components/toast"

import type { Publishing } from "@/components/settings/cloudflare-settings"
import { addressSuffix } from "@/lib/publish-address"

/** The apps on the internet, and what decides which ones are and who may open them. */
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
  const [emails, setEmails] = React.useState(publishing.emails.join(", "))
  const [publishAll, setPublishAll] = React.useState(publishing.publish_all)
  const [protectAll, setProtectAll] = React.useState(publishing.protect_all)
  const [excluded, setExcluded] = React.useState(publishing.excluded)
  const [error, setError] = React.useState<string | null>(null)
  const [busy, setBusy] = React.useState(false)

  const dirty =
    emails !== publishing.emails.join(", ") ||
    publishAll !== publishing.publish_all ||
    protectAll !== publishing.protect_all ||
    excluded.join() !== publishing.excluded.join()

  async function run(
    call: Promise<{ data?: Publishing; error?: unknown }>
  ): Promise<Publishing | null> {
    setBusy(true)
    const { data, error: err } = await call
    setBusy(false)
    if (!data) {
      setError(errorMessage(err))
      // Part of it may have been saved or done all the same.
      await onReload()
      return null
    }
    setError(null)
    onSaved(data)
    return data
  }

  async function save(e: React.FormEvent) {
    e.preventDefault()
    const data = await run(
      api.PUT("/api/publish", {
        body: {
          emails: emails.split(",").filter((email) => email.trim()),
          publish_all: publishAll,
          protect_all: protectAll,
          excluded,
        },
      })
    )
    if (!data) return
    setEmails(data.emails.join(", "))
    setExcluded(data.excluded)
    toast.add({ type: "success", title: t("publish.saved") })
  }

  // Athena's address first, then the ones it had before, which can be removed.
  const athena = [
    ...(publishing.athena_url
      ? [{ url: publishing.athena_url, old: false }]
      : []),
    ...publishing.old_athena_urls.map((url) => ({ url, old: true })),
  ].map((a) => ({ ...a, hostname: new URL(a.url).hostname }))

  async function remove({ app, hostname, target }: Publishing["apps"][number]) {
    const data = await run(
      target
        ? api.DELETE("/api/publish/mappings/{hostname}", {
            params: { path: { hostname } },
          })
        : api.DELETE("/api/publish/apps/{name}", {
            params: { path: { name: app } },
          })
    )
    // Removing one leaves it out of "every app": not an unsaved change.
    if (data) setExcluded(data.excluded)
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("publish.title")}</CardTitle>
        <CardDescription>{t("publish.description")}</CardDescription>
      </CardHeader>
      <CardContent>
        <FieldGroup>
          {publishing.missing.length > 0 ? (
            <Alert>
              <AlertDescription>
                {quick ? t("publish.quickMode") : t("publish.needDomain")}
              </AlertDescription>
            </Alert>
          ) : null}
          {athena.length + publishing.apps.length > 0 ? (
            <ItemGroup>
              {athena.map(({ hostname, url, old }) => (
                <Item key={hostname} variant="outline" size="sm">
                  <ItemContent className="min-w-0">
                    <ItemTitle>Athena</ItemTitle>
                    <ItemDescription className="font-mono break-all">
                      {hostname}
                    </ItemDescription>
                  </ItemContent>
                  <ItemActions>
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      aria-label={t("publish.visit", { name: hostname })}
                      render={
                        <a href={url} target="_blank" rel="noreferrer" />
                      }
                      nativeButton={false}
                    >
                      <ExternalLinkIcon />
                    </Button>
                    {old ? (
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon-sm"
                        aria-label={t("publish.removeApp", { name: hostname })}
                        disabled={busy}
                        onClick={() =>
                          void run(
                            api.DELETE("/api/publish/athena/{hostname}", {
                              params: { path: { hostname } },
                            })
                          )
                        }
                      >
                        <Trash2Icon />
                      </Button>
                    ) : null}
                  </ItemActions>
                </Item>
              ))}
              {publishing.apps.map((app) => (
                <Item key={app.hostname} variant="outline" size="sm">
                  <ItemContent className="min-w-0">
                    <ItemTitle>
                      {app.target ?? app.app}
                      {app.protected ? (
                        <LockIcon
                          className="size-3.5 text-muted-foreground"
                          aria-label={t("publish.protected")}
                        />
                      ) : null}
                    </ItemTitle>
                    <ItemDescription className="font-mono break-all">
                      {app.hostname}
                    </ItemDescription>
                  </ItemContent>
                  <ItemActions>
                    <Button
                      variant="ghost"
                      size="icon-sm"
                      aria-label={t("publish.visit", { name: app.hostname })}
                      render={
                        <a href={app.url} target="_blank" rel="noreferrer" />
                      }
                      nativeButton={false}
                    >
                      <ExternalLinkIcon />
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon-sm"
                      aria-label={t("publish.removeApp", {
                        name: app.hostname,
                      })}
                      disabled={busy}
                      onClick={() => void remove(app)}
                    >
                      <Trash2Icon />
                    </Button>
                  </ItemActions>
                </Item>
              ))}
            </ItemGroup>
          ) : (
            <p className="text-sm text-muted-foreground">
              {t("publish.noApps")}
            </p>
          )}
          {publishing.error ? (
            <Field orientation="horizontal">
              <FieldContent>
                <FieldError>{publishing.error}</FieldError>
              </FieldContent>
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={busy}
                onClick={() => void run(api.POST("/api/publish/sync"))}
              >
                {t("publish.retry")}
              </Button>
            </Field>
          ) : null}

          {publishing.missing.length === 0 ? (
            <>
              <FieldSeparator />
              <AddMapping publishing={publishing} onSaved={onSaved} />
            </>
          ) : null}
          <FieldSeparator />
        </FieldGroup>
        <form onSubmit={save} className="pt-6">
          <FieldGroup>
            <Field>
              <FieldLabel htmlFor="publish-emails">
                {t("publish.emails")}
              </FieldLabel>
              <Input
                id="publish-emails"
                value={emails}
                placeholder="you@example.com"
                autoComplete="off"
                onChange={(e) => setEmails(e.target.value)}
              />
              <FieldDescription>{t("publish.emailsHelp")}</FieldDescription>
            </Field>
            <Field orientation="horizontal">
              <FieldContent>
                <FieldLabel htmlFor="publish-all">
                  {t("publish.all")}
                </FieldLabel>
                <FieldDescription>{t("publish.allHelp")}</FieldDescription>
              </FieldContent>
              <Switch
                id="publish-all"
                checked={publishAll}
                onCheckedChange={setPublishAll}
              />
            </Field>
            {publishAll ? (
              <Field orientation="horizontal">
                <FieldContent>
                  <FieldLabel htmlFor="publish-all-protect">
                    {t("publish.protect")}
                  </FieldLabel>
                  <FieldDescription>
                    {t("publish.protectHelp")}
                  </FieldDescription>
                </FieldContent>
                <Switch
                  id="publish-all-protect"
                  checked={protectAll}
                  onCheckedChange={setProtectAll}
                />
              </Field>
            ) : null}
            {publishAll && publishing.app_names.length > 0 ? (
              <FieldSet>
                <FieldLegend variant="label">{t("publish.apps")}</FieldLegend>
                <FieldGroup className="gap-3">
                  {publishing.app_names.map((app) => (
                    <Field key={app} orientation="horizontal">
                      <Checkbox
                        id={`publish-app-${app}`}
                        checked={!excluded.includes(app)}
                        onCheckedChange={(checked) =>
                          setExcluded(
                            checked
                              ? excluded.filter((name) => name !== app)
                              : [...excluded, app].sort()
                          )
                        }
                      />
                      <FieldLabel htmlFor={`publish-app-${app}`}>
                        {app}
                      </FieldLabel>
                    </Field>
                  ))}
                </FieldGroup>
              </FieldSet>
            ) : null}
            {error ? <FieldError>{error}</FieldError> : null}
            <Button
              type="submit"
              disabled={busy || !dirty}
              className="self-start"
            >
              {t("publish.save")}
            </Button>
          </FieldGroup>
        </form>
      </CardContent>
    </Card>
  )
}

/** A subdomain for any local address, such as a service Athena doesn't run. */
function AddMapping({
  publishing,
  onSaved,
}: {
  publishing: Publishing
  onSaved: (next: Publishing) => void
}) {
  const { t } = useTranslation("settings")
  const [subdomain, setSubdomain] = React.useState("")
  const [target, setTarget] = React.useState("")
  const [protect, setProtect] = React.useState(true)
  const [error, setError] = React.useState<string | null>(null)
  const [busy, setBusy] = React.useState(false)

  async function add(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    const { data, error: err } = await api.POST("/api/publish/mappings", {
      body: { subdomain, target, protect },
    })
    setBusy(false)
    if (!data) {
      setError(errorMessage(err))
      return
    }
    setError(null)
    setSubdomain("")
    setTarget("")
    onSaved(data)
  }

  return (
    <form onSubmit={add}>
      <FieldSet>
        <FieldLegend variant="label">{t("publish.mapping")}</FieldLegend>
        <FieldDescription>{t("publish.mappingHelp")}</FieldDescription>
        <FieldGroup>
          <Field>
            <FieldLabel htmlFor="mapping-name">
              {t("publish.subdomain")}
            </FieldLabel>
            <InputGroup>
              <InputGroupInput
                id="mapping-name"
                value={subdomain}
                placeholder="hermes"
                autoComplete="off"
                required
                onChange={(e) => setSubdomain(e.target.value)}
              />
              <InputGroupAddon align="inline-end">
                <InputGroupText>
                  {addressSuffix(publishing.domain, publishing.base)}
                </InputGroupText>
              </InputGroupAddon>
            </InputGroup>
          </Field>
          <Field>
            <FieldLabel htmlFor="mapping-target">
              {t("publish.target")}
            </FieldLabel>
            <Input
              id="mapping-target"
              value={target}
              placeholder="http://localhost:9119"
              autoComplete="off"
              required
              onChange={(e) => setTarget(e.target.value)}
            />
          </Field>
          <Field orientation="horizontal">
            <FieldContent>
              <FieldLabel htmlFor="mapping-protect">
                {t("publish.protect")}
              </FieldLabel>
              <FieldDescription>{t("publish.protectHelp")}</FieldDescription>
            </FieldContent>
            <Switch
              id="mapping-protect"
              checked={protect}
              onCheckedChange={setProtect}
            />
          </Field>
          {error ? <FieldError>{error}</FieldError> : null}
          <Button
            type="submit"
            variant="outline"
            disabled={busy}
            className="self-start"
          >
            {t("publish.addMapping")}
          </Button>
        </FieldGroup>
      </FieldSet>
    </form>
  )
}
