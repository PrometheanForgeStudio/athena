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
import { Input } from "@workspace/ui/components/input"
import {
  InputGroup,
  InputGroupAddon,
  InputGroupInput,
  InputGroupText,
} from "@workspace/ui/components/input-group"
import { Skeleton } from "@workspace/ui/components/skeleton"
import { Switch } from "@workspace/ui/components/switch"
import { toast } from "@workspace/ui/components/toast"

import { addressSuffix } from "@/lib/publish-address"

type Publishing = Schemas["PublishingOut"]

/** What an address leads to. A mapping without a hostname is a new one. */
export type Subject =
  | { kind: "athena" }
  | { kind: "app"; name: string }
  | { kind: "mapping"; hostname: string | null }

/** One app's Cloudflare subdomain. Open while `name` is set. */
export function PublicAddressDialog({
  name,
  onClose,
}: {
  name: string | null
  onClose: () => void
}) {
  return (
    <AddressDialog
      subject={name ? { kind: "app", name } : null}
      onClose={onClose}
    />
  )
}

/** Create, edit or remove one public address. Open while `subject` is set. */
export function AddressDialog({
  subject,
  onClose,
}: {
  subject: Subject | null
  onClose: () => void
}) {
  return (
    <Dialog open={subject !== null} onOpenChange={(open) => !open && onClose()}>
      {subject ? (
        <DialogContent>
          <Body subject={subject} onClose={onClose} />
        </DialogContent>
      ) : null}
    </Dialog>
  )
}

function Body({ subject, onClose }: { subject: Subject; onClose: () => void }) {
  const { t } = useTranslation("settings")
  const [publishing, setPublishing] = React.useState<Publishing | null>(null)
  const [error, setError] = React.useState<string | null>(null)

  React.useEffect(() => {
    void api.GET("/api/publish").then(({ data, error: err }) => {
      if (data) setPublishing(data)
      else setError(errorMessage(err))
    })
  }, [])

  const title =
    subject.kind === "athena"
      ? t("publish.dialogTitle", { name: "Athena" })
      : subject.kind === "app"
        ? t("publish.dialogTitle", { name: subject.name })
        : t(subject.hostname ? "publish.mappingTitle" : "publish.addAddress")

  return (
    <>
      <DialogHeader>
        <DialogTitle>{title}</DialogTitle>
        <DialogDescription>
          {t(
            subject.kind === "athena"
              ? "publish.athenaDescription"
              : subject.kind === "app"
                ? "publish.dialogDescription"
                : "publish.mappingHelp"
          )}
        </DialogDescription>
      </DialogHeader>
      {publishing ? (
        <Form subject={subject} publishing={publishing} onClose={onClose} />
      ) : error ? (
        <FieldError>{error}</FieldError>
      ) : (
        <Skeleton className="h-20 w-full" />
      )}
    </>
  )
}

function Form({
  subject,
  publishing,
  onClose,
}: {
  subject: Subject
  publishing: Publishing
  onClose: () => void
}) {
  const { t } = useTranslation("settings")
  const entry =
    subject.kind === "app"
      ? publishing.apps.find((a) => a.app === subject.name)
      : subject.kind === "mapping" && subject.hostname
        ? publishing.apps.find((a) => a.hostname === subject.hostname)
        : undefined
  const athena = subject.kind === "athena"
  const hostname = athena ? publishing.athena_host : (entry?.hostname ?? "")
  const created = athena ? publishing.athena_url !== null : !!entry
  const suffix = addressSuffix(publishing.domain, publishing.base)

  const [subdomain, setSubdomain] = React.useState(() => {
    if (hostname.endsWith(suffix)) return hostname.slice(0, -suffix.length)
    if (athena) return "athena"
    return subject.kind === "app" ? subject.name.replaceAll("_", "-") : ""
  })
  const [target, setTarget] = React.useState(entry?.target ?? "")
  const [protect, setProtect] = React.useState(
    athena ? publishing.athena_protected : (entry?.protected ?? true)
  )
  const [error, setError] = React.useState<string | null>(null)
  const [busy, setBusy] = React.useState(false)

  async function run(
    call: Promise<{ data?: Publishing; error?: unknown }>,
    done: string
  ) {
    setBusy(true)
    setError(null)
    const { data, error: err } = await call
    setBusy(false)
    if (!data) {
      setError(errorMessage(err))
      return
    }
    toast.add({ type: "success", title: done })
    onClose()
  }

  function save(e: React.FormEvent) {
    e.preventDefault()
    void run(
      subject.kind === "athena"
        ? api.PUT("/api/publish/athena", { body: { subdomain, protect } })
        : entry
          ? api.PUT("/api/publish/addresses/{hostname}", {
              params: { path: { hostname: entry.hostname } },
              body: { subdomain, protect, target: target || null },
            })
          : subject.kind === "app"
            ? api.PUT("/api/publish/apps/{name}", {
                params: { path: { name: subject.name } },
                body: { subdomain, protect },
              })
            : api.POST("/api/publish/mappings", {
                body: { subdomain, target, protect },
              }),
      t("publish.saved")
    )
  }

  function remove() {
    void run(
      athena
        ? api.DELETE("/api/publish/athena/{hostname}", {
            params: { path: { hostname } },
          })
        : subject.kind === "app"
          ? api.DELETE("/api/publish/apps/{name}", {
              params: { path: { name: subject.name } },
            })
          : api.DELETE("/api/publish/mappings/{hostname}", {
              params: { path: { hostname } },
            }),
      t("publish.removed")
    )
  }

  if (publishing.missing.length > 0 && !created) {
    return (
      <p className="text-sm">
        <Link href="/settings/tunnel" className="underline">
          {t("publish.setUp")}
        </Link>
      </p>
    )
  }

  return (
    <form onSubmit={save} className="flex flex-col gap-4">
      <FieldGroup>
        {created ? (
          <a
            href={`https://${hostname}`}
            target="_blank"
            rel="noreferrer"
            className="font-mono text-sm break-all underline"
          >
            https://{hostname}
          </a>
        ) : null}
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
              <InputGroupText>{suffix}</InputGroupText>
            </InputGroupAddon>
          </InputGroup>
        </Field>
        {subject.kind === "mapping" ? (
          <Field>
            <FieldLabel htmlFor="publish-target">
              {t("publish.target")}
            </FieldLabel>
            <Input
              id="publish-target"
              value={target}
              placeholder="http://localhost:9119"
              autoComplete="off"
              required
              onChange={(e) => setTarget(e.target.value)}
            />
          </Field>
        ) : null}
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
        {error ? <FieldError>{error}</FieldError> : null}
      </FieldGroup>
      <DialogFooter>
        <Button type="button" variant="outline" onClick={onClose}>
          {t("publish.close")}
        </Button>
        {created ? (
          <Button
            type="button"
            variant="destructive"
            disabled={busy}
            onClick={remove}
          >
            {t("publish.remove")}
          </Button>
        ) : null}
        <Button type="submit" disabled={busy || publishing.missing.length > 0}>
          {created ? t("publish.save") : t("publish.publish")}
        </Button>
      </DialogFooter>
    </form>
  )
}
