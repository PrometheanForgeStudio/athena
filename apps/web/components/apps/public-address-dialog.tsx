"use client"

import * as React from "react"
import Link from "next/link"
import { useTranslation } from "react-i18next"

import { api, errorMessage, type Schemas } from "@workspace/api-client"
import { Button } from "@workspace/ui/components/button"
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@workspace/ui/components/dialog"
import {
  Field,
  FieldContent,
  FieldDescription,
  FieldError,
  FieldGroup,
  FieldLabel,
} from "@workspace/ui/components/field"
import {
  InputGroup,
  InputGroupAddon,
  InputGroupInput,
  InputGroupText,
} from "@workspace/ui/components/input-group"
import { Skeleton } from "@workspace/ui/components/skeleton"
import { Switch } from "@workspace/ui/components/switch"

import { addressSuffix } from "@/lib/publish-address"

type Publishing = Schemas["PublishingOut"]

/** One app's Cloudflare subdomain. Open while `name` is set. */
export function PublicAddressDialog({
  name,
  onClose,
}: {
  name: string | null
  onClose: () => void
}) {
  return (
    <Dialog open={name !== null} onOpenChange={(open) => !open && onClose()}>
      {name ? (
        <DialogContent>
          <Body key={name} name={name} onClose={onClose} />
        </DialogContent>
      ) : null}
    </Dialog>
  )
}

function Body({ name, onClose }: { name: string; onClose: () => void }) {
  const { t } = useTranslation("settings")
  const [publishing, setPublishing] = React.useState<Publishing | null>(null)
  const [subdomain, setSubdomain] = React.useState(name.replaceAll("_", "-"))
  const [protect, setProtect] = React.useState(true)
  const [error, setError] = React.useState<string | null>(null)
  const [busy, setBusy] = React.useState(false)
  const published = publishing?.apps.find((a) => a.app === name)
  const ready = publishing?.missing.length === 0

  React.useEffect(() => {
    void api.GET("/api/publish").then(({ data, error: err }) => {
      if (data) setPublishing(data)
      else setError(errorMessage(err))
    })
  }, [])

  async function run(
    call: Promise<{ data?: Publishing; error?: unknown }>
  ): Promise<void> {
    setBusy(true)
    setError(null)
    const { data, error: err } = await call
    setBusy(false)
    if (data) setPublishing(data)
    else setError(errorMessage(err))
  }

  function publish(e: React.FormEvent) {
    e.preventDefault()
    void run(
      api.PUT("/api/publish/apps/{name}", {
        params: { path: { name } },
        body: { subdomain, protect },
      })
    )
  }

  return (
    <form onSubmit={publish} className="flex flex-col gap-4">
      <DialogHeader>
        <DialogTitle>{t("publish.dialogTitle", { name })}</DialogTitle>
        <DialogDescription>{t("publish.dialogDescription")}</DialogDescription>
      </DialogHeader>
      <FieldGroup>
        {!publishing ? (
          error ? null : (
            <Skeleton className="h-20 w-full" />
          )
        ) : published ? (
          <p className="text-sm break-all">
            <a
              href={published.url}
              target="_blank"
              rel="noreferrer"
              className="font-mono underline"
            >
              {published.url}
            </a>
            <span className="block text-muted-foreground">
              {published.protected ? t("publish.protected") : t("publish.open")}
            </span>
          </p>
        ) : ready ? (
          <>
            <Field>
              <FieldLabel htmlFor="publish-name">
                {t("publish.subdomain")}
              </FieldLabel>
              <InputGroup>
                <InputGroupInput
                  id="publish-name"
                  value={subdomain}
                  onChange={(e) => setSubdomain(e.target.value)}
                  autoComplete="off"
                  required
                />
                <InputGroupAddon align="inline-end">
                  <InputGroupText>
                    {addressSuffix(publishing.domain, publishing.base)}
                  </InputGroupText>
                </InputGroupAddon>
              </InputGroup>
            </Field>
            <Field orientation="horizontal">
              <FieldContent>
                <FieldLabel htmlFor="publish-protect">
                  {t("publish.protect")}
                </FieldLabel>
                <FieldDescription>{t("publish.protectHelp")}</FieldDescription>
              </FieldContent>
              <Switch
                id="publish-protect"
                checked={protect}
                onCheckedChange={setProtect}
              />
            </Field>
          </>
        ) : (
          <p className="text-sm">
            <Link href="/settings/tunnel" className="underline">
              {t("publish.setUp")}
            </Link>
          </p>
        )}
        {error ? <FieldError>{error}</FieldError> : null}
      </FieldGroup>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onClose}>
          {t("publish.close")}
        </Button>
        {published ? (
          <Button
            type="button"
            variant="destructive"
            disabled={busy}
            onClick={() =>
              void run(
                api.DELETE("/api/publish/apps/{name}", {
                  params: { path: { name } },
                })
              )
            }
          >
            {t("publish.remove")}
          </Button>
        ) : ready ? (
          <Button type="submit" disabled={busy}>
            {t("publish.publish")}
          </Button>
        ) : null}
      </DialogFooter>
    </form>
  )
}
