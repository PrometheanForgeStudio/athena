"use client"

import * as React from "react"
import { useTranslation } from "react-i18next"
import { DownloadIcon, Trash2Icon } from "lucide-react"

import { api, errorMessage, type Schemas } from "@workspace/api-client"
import { Button } from "@workspace/ui/components/button"
import { Input } from "@workspace/ui/components/input"
import { Skeleton } from "@workspace/ui/components/skeleton"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@workspace/ui/components/table"
import { toast } from "@workspace/ui/components/toast"

import {
  ConfirmDialog,
  type Confirmation,
} from "@/components/containers/confirm-dialog"
import { JobDialog } from "@/components/job-dialog"
import { formatBytes } from "@/lib/format"
import i18n from "@/lib/i18n"

type Image = Schemas["ImageOut"]

const short = (id: string) => id.replace("sha256:", "").slice(0, 12)

export function ImagesTable() {
  const { t } = useTranslation("containers")
  const [images, setImages] = React.useState<Image[] | null>(null)
  const [error, setError] = React.useState<string | null>(null)
  const [reference, setReference] = React.useState("")
  const [job, setJob] = React.useState<Schemas["JobOut"] | null>(null)
  const [ask, setAsk] = React.useState<Confirmation | null>(null)

  const load = React.useCallback(async () => {
    const { data, error: err } = await api.GET("/api/containers/images")
    if (data) {
      setImages(data)
      setError(null)
    } else {
      setError(errorMessage(err, i18n.t("containers:images.listFailed")))
    }
  }, [])

  // A pull can finish after its dialog was closed, so keep reading the list.
  React.useEffect(() => {
    void load()
    const timer = window.setInterval(load, 10_000)
    return () => window.clearInterval(timer)
  }, [load])

  function failed(title: string, err: unknown) {
    toast.add({ type: "error", title, description: errorMessage(err) })
  }

  async function pull(e: React.FormEvent) {
    e.preventDefault()
    const { data, error: err } = await api.POST("/api/containers/images/pull", {
      body: { image: reference.trim() },
    })
    if (data) setJob(data)
    else failed(t("images.pullFailed"), err)
  }

  async function remove(image: Image, name: string) {
    const { error: err } = await api.DELETE(
      "/api/containers/images/{image_id}",
      { params: { path: { image_id: image.id } } }
    )
    if (err) failed(t("remove.extraFailed", { name }), err)
    await load()
  }

  async function prune(all: boolean) {
    const { data, error: err } = await api.POST(
      "/api/containers/images/prune",
      { params: { query: { all } } }
    )
    if (data) {
      toast.add({
        type: "success",
        title: t("images.pruned", {
          count: data.removed,
          size: formatBytes(data.reclaimed),
        }),
      })
    } else failed(t("images.pruneFailed"), err)
    await load()
  }

  // What "Remove all unused" and "Remove untagged" would take.
  const unused = (images ?? []).filter((i) => i.containers.length === 0)
  const spare = unused.filter((i) => i.tags.length === 0)
  const sizeOf = (list: Image[]) =>
    formatBytes(list.reduce((sum, i) => sum + i.size, 0))

  if (error && !images) return <p className="p-4 text-destructive">{error}</p>
  if (!images) return <Skeleton className="h-24 w-full" />

  return (
    <div className="flex flex-col gap-3">
      <form className="flex flex-wrap gap-2" onSubmit={pull}>
        <Input
          className="w-full sm:w-72"
          aria-label={t("images.reference")}
          placeholder="nginx:latest"
          value={reference}
          onChange={(e) => setReference(e.target.value)}
        />
        <Button type="submit" disabled={!reference.trim() || job !== null}>
          <DownloadIcon />
          {t("images.pull")}
        </Button>
        <Button
          type="button"
          variant="outline"
          className="sm:ml-auto"
          disabled={spare.length === 0}
          onClick={() =>
            setAsk({
              title: t("images.pruneTitle"),
              description: t("images.pruneDescription", {
                count: spare.length,
                size: sizeOf(spare),
              }),
              action: t("images.prune"),
              run: () => void prune(false),
            })
          }
        >
          {t("images.prune")}
        </Button>
        <Button
          type="button"
          variant="outline"
          disabled={unused.length === 0}
          onClick={() =>
            setAsk({
              title: t("images.pruneAllTitle"),
              description: t("images.pruneAllDescription", {
                count: unused.length,
                size: sizeOf(unused),
              }),
              action: t("images.pruneAll"),
              run: () => void prune(true),
            })
          }
        >
          {t("images.pruneAll")}
        </Button>
      </form>
      <div className="overflow-hidden rounded-lg border">
        <Table>
          <TableHeader className="bg-muted">
            <TableRow>
              <TableHead>{t("table.image")}</TableHead>
              <TableHead className="hidden sm:table-cell">
                {t("images.size")}
              </TableHead>
              <TableHead className="hidden md:table-cell">
                {t("networks.usedBy")}
              </TableHead>
              <TableHead className="w-10">
                <span className="sr-only">{t("table.actions")}</span>
              </TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {images.length === 0 && (
              <TableRow>
                <TableCell
                  colSpan={4}
                  className="text-center text-muted-foreground"
                >
                  {t("images.none")}
                </TableCell>
              </TableRow>
            )}
            {images.map((image) => {
              const name = image.tags[0] ?? short(image.id)
              return (
                <TableRow key={image.id}>
                  <TableCell className="max-w-48 font-medium sm:max-w-72">
                    {image.tags.length > 0 ? (
                      image.tags.map((tag) => (
                        <div key={tag} className="truncate">
                          {tag}
                        </div>
                      ))
                    ) : (
                      <span className="text-muted-foreground">
                        {t("images.untagged", { id: short(image.id) })}
                      </span>
                    )}
                  </TableCell>
                  <TableCell className="hidden sm:table-cell">
                    {formatBytes(image.size)}
                  </TableCell>
                  <TableCell className="hidden max-w-48 truncate text-muted-foreground md:table-cell">
                    {image.containers.join(", ") || "—"}
                  </TableCell>
                  <TableCell>
                    <Button
                      variant="ghost"
                      size="icon"
                      aria-label={t("volumes.remove", { name })}
                      disabled={image.containers.length > 0}
                      onClick={() =>
                        setAsk({
                          title: t("table.removeTitle", { name }),
                          description: t("images.removeDescription"),
                          action: t("table.remove"),
                          run: () => void remove(image, name),
                        })
                      }
                    >
                      <Trash2Icon />
                    </Button>
                  </TableCell>
                </TableRow>
              )
            })}
          </TableBody>
        </Table>
      </div>
      <JobDialog
        key={job?.id}
        job={job}
        onFinished={(ok) => {
          if (ok) setReference("")
          void load()
        }}
        onClose={() => setJob(null)}
      />
      <ConfirmDialog ask={ask} onClose={() => setAsk(null)} />
    </div>
  )
}
