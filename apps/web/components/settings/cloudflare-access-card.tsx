"use client"

import * as React from "react"
import { useTranslation } from "react-i18next"

import { api, errorMessage } from "@workspace/api-client"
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
  FieldSet,
} from "@workspace/ui/components/field"
import { Input } from "@workspace/ui/components/input"
import { Switch } from "@workspace/ui/components/switch"
import { toast } from "@workspace/ui/components/toast"

import type { Publishing } from "@/components/settings/cloudflare-settings"

/** Who may open protected addresses, and whether new apps are published. */
export function CloudflareAccessCard({
  publishing,
  onSaved,
  onReload,
}: {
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
  // Removing an app's address leaves it out: not an unsaved change.
  const [seen, setSeen] = React.useState(publishing.excluded.join())
  if (seen !== publishing.excluded.join()) {
    setSeen(publishing.excluded.join())
    setExcluded(publishing.excluded)
  }

  const dirty =
    emails !== publishing.emails.join(", ") ||
    publishAll !== publishing.publish_all ||
    protectAll !== publishing.protect_all ||
    excluded.join() !== publishing.excluded.join()

  async function save(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    const { data, error: err } = await api.PUT("/api/publish", {
      body: {
        emails: emails.split(",").filter((email) => email.trim()),
        publish_all: publishAll,
        protect_all: protectAll,
        excluded,
      },
    })
    setBusy(false)
    if (!data) {
      setError(errorMessage(err))
      // Part of it may have been saved all the same.
      await onReload()
      return
    }
    setError(null)
    setEmails(data.emails.join(", "))
    onSaved(data)
    toast.add({ type: "success", title: t("publish.saved") })
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>{t("publish.accessTitle")}</CardTitle>
        <CardDescription>{t("publish.accessDescription")}</CardDescription>
      </CardHeader>
      <CardContent>
        <form onSubmit={save}>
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
