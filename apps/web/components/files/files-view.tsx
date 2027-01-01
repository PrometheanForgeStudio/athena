"use client"

import * as React from "react"
import Link from "next/link"
import { useRouter, useSearchParams } from "next/navigation"
import { useTranslation } from "react-i18next"
import {
  CloudIcon,
  CopyIcon,
  DownloadIcon,
  EllipsisVerticalIcon,
  EyeIcon,
  FolderInputIcon,
  FolderOpenIcon,
  FolderPlusIcon,
  HardDriveIcon,
  PencilIcon,
  RefreshCwIcon,
  Settings2Icon,
  Share2Icon,
  Trash2Icon,
  UploadIcon,
  XIcon,
} from "lucide-react"

import { api, errorMessage, type Schemas } from "@workspace/api-client"
import {
  Alert,
  AlertDescription,
  AlertTitle,
} from "@workspace/ui/components/alert"
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@workspace/ui/components/alert-dialog"
import { Badge } from "@workspace/ui/components/badge"
import {
  Breadcrumb,
  BreadcrumbItem,
  BreadcrumbLink,
  BreadcrumbList,
  BreadcrumbPage,
  BreadcrumbSeparator,
} from "@workspace/ui/components/breadcrumb"
import { Button } from "@workspace/ui/components/button"
import { Checkbox } from "@workspace/ui/components/checkbox"
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@workspace/ui/components/dialog"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "@workspace/ui/components/dropdown-menu"
import {
  Empty,
  EmptyContent,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@workspace/ui/components/empty"
import { Field, FieldError, FieldLabel } from "@workspace/ui/components/field"
import { Input } from "@workspace/ui/components/input"
import { Label } from "@workspace/ui/components/label"
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectLabel,
  SelectTrigger,
  SelectValue,
} from "@workspace/ui/components/select"
import { Skeleton } from "@workspace/ui/components/skeleton"
import { Spinner } from "@workspace/ui/components/spinner"
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@workspace/ui/components/table"
import { toast } from "@workspace/ui/components/toast"
import { Toggle } from "@workspace/ui/components/toggle"
import { cn } from "@workspace/ui/lib/utils"

import { useAuth } from "@/components/auth-provider"
import { useRemotes } from "@/components/cloud/use-remotes"
import { FilePreview } from "@/components/files/file-preview"
import {
  downloadUrl,
  type FileEntry,
  folderHref,
  formatModified,
  iconOf,
  isRemote,
  type Location,
  locationLabel,
  sameSource,
  type Source,
  sourceFromKey,
  sourceKey,
  zipUrl,
} from "@/components/files/file-utils"
import { LocationsDialog } from "@/components/files/locations-dialog"
import { ShareDialog, type ShareTarget } from "@/components/files/share-dialog"
import {
  TransferDialog,
  type TransferRequest,
  type TransferStart,
} from "@/components/files/transfer-dialog"
import { UploadsPanel } from "@/components/files/uploads-panel"
import { useUploads } from "@/components/files/use-uploads"
import { JobDialog } from "@/components/job-dialog"
import { formatBytes } from "@/lib/format"
import { currentLocale } from "@/lib/i18n"

type Job = Schemas["JobOut"]
type Listing = Schemas["Listing"]
type ListState =
  | { status: "loading" }
  | { status: "ok"; data: Listing }
  | { status: "error"; error: string; code: number }

const HIDDEN_KEY = "athena.files.hidden"

function readShowHidden(): boolean {
  try {
    return localStorage.getItem(HIDDEN_KEY) === "1"
  } catch {
    return false
  }
}

/** A name prompt for New folder and Rename. */
function NameDialog({
  title,
  action,
  initial,
  onClose,
  onSubmit,
}: {
  title: string | null
  action: string
  initial: string
  onClose: () => void
  onSubmit: (name: string) => Promise<string | null>
}) {
  const { t } = useTranslation("files")
  const [name, setName] = React.useState(initial)
  const [error, setError] = React.useState<string | null>(null)
  const [pending, setPending] = React.useState(false)
  const inputRef = React.useRef<HTMLInputElement>(null)

  React.useEffect(() => {
    setName(initial)
    setError(null)
  }, [initial, title])

  async function submit(event: React.FormEvent) {
    event.preventDefault()
    setPending(true)
    const failed = await onSubmit(name.trim())
    setPending(false)
    setError(failed)
  }

  return (
    <Dialog open={title !== null} onOpenChange={(o) => !o && onClose()}>
      <DialogContent className="sm:max-w-md" initialFocus={inputRef}>
        <form onSubmit={submit} className="flex flex-col gap-4">
          <DialogHeader>
            <DialogTitle>{title}</DialogTitle>
          </DialogHeader>
          <Field data-invalid={error ? true : undefined}>
            <FieldLabel htmlFor="entry-name">{t("nameDialog.name")}</FieldLabel>
            <Input
              ref={inputRef}
              id="entry-name"
              value={name}
              onChange={(e) => setName(e.target.value)}
              onFocus={(e) => {
                // Select the name without its extension, like a desktop file manager.
                const dot = e.target.value.lastIndexOf(".")
                e.target.setSelectionRange(
                  0,
                  dot > 0 ? dot : e.target.value.length
                )
              }}
              aria-invalid={error ? true : undefined}
              required
            />
            {error ? <FieldError>{error}</FieldError> : null}
          </Field>
          <DialogFooter>
            <Button type="button" variant="outline" onClick={onClose}>
              {t("nameDialog.cancel")}
            </Button>
            <Button type="submit" disabled={pending || !name.trim()}>
              {pending ? <Spinner data-icon="inline-start" /> : null}
              {action}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}

function DeleteDialog({
  names,
  remote,
  onClose,
  onConfirm,
}: {
  names: string[] | null
  /** On a remote there's no trash: deletes are permanent. */
  remote: boolean
  onClose: () => void
  onConfirm: (permanent: boolean) => void
}) {
  const { t } = useTranslation("files")
  const [permanent, setPermanent] = React.useState(false)
  React.useEffect(() => setPermanent(false), [names])
  const title =
    names?.length === 1
      ? t("deleteDialog.titleOne", { name: names[0] })
      : t("deleteDialog.titleMany", { count: names?.length ?? 0 })
  return (
    <AlertDialog open={names !== null} onOpenChange={(o) => !o && onClose()}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>{title}</AlertDialogTitle>
          <AlertDialogDescription>
            {remote
              ? t("deleteDialog.remote")
              : permanent
                ? t("deleteDialog.permanent")
                : t("deleteDialog.trash")}
          </AlertDialogDescription>
        </AlertDialogHeader>
        {remote ? null : (
          <div className="flex items-center gap-2">
            <Checkbox
              id="delete-permanent"
              checked={permanent}
              onCheckedChange={(c) => setPermanent(c === true)}
            />
            <Label htmlFor="delete-permanent">
              {t("deleteDialog.permanentLabel")}
            </Label>
          </div>
        )}
        <AlertDialogFooter>
          <AlertDialogCancel>{t("deleteDialog.cancel")}</AlertDialogCancel>
          <AlertDialogAction
            variant="destructive"
            onClick={() => onConfirm(permanent)}
          >
            {t("deleteDialog.confirm")}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}

/** The file manager: one location or cloud remote at a time, a folder per URL
 * (?loc=&path= or ?remote=&path=). */
export function FilesView() {
  const { t } = useTranslation("files")
  const router = useRouter()
  const params = useSearchParams()
  const { user } = useAuth()
  const { remotes } = useRemotes()
  const [locations, setLocations] = React.useState<Location[] | null>(null)
  const [locationsOpen, setLocationsOpen] = React.useState(false)
  const [list, setList] = React.useState<ListState>({ status: "loading" })
  const [selected, setSelected] = React.useState<Set<string>>(new Set())
  const [showHidden, setShowHidden] = React.useState(false)
  const [preview, setPreview] = React.useState<FileEntry | null>(null)
  const [naming, setNaming] = React.useState<
    { kind: "folder" } | { kind: "rename"; entry: FileEntry } | null
  >(null)
  const [deleting, setDeleting] = React.useState<string[] | null>(null)
  const [transfer, setTransfer] = React.useState<TransferRequest | null>(null)
  const [job, setJob] = React.useState<Job | null>(null)
  const [sharing, setSharing] = React.useState<ShareTarget | null>(null)
  const [dragging, setDragging] = React.useState(false)
  const fileInput = React.useRef<HTMLInputElement>(null)

  React.useEffect(() => setShowHidden(readShowHidden()), [])

  const loadLocations = React.useCallback(async () => {
    const { data } = await api.GET("/api/files/locations")
    // Your own folder first, so it is what opens by default.
    const mine = (l: Location) => (l.owner_id === user.id ? 0 : 1)
    setLocations((data ?? []).slice().sort((a, b) => mine(a) - mine(b)))
  }, [user.id])
  React.useEffect(() => {
    void loadLocations()
  }, [loadLocations])

  const remoteName = params.get("remote")
  const requested = Number(params.get("loc")) || null
  const path = params.get("path") ?? ""
  const remote = remoteName
    ? remotes?.find((r) => r.name === remoteName)
    : undefined
  const location = remoteName
    ? undefined
    : (locations?.find((l) => l.id === requested) ??
      (requested === null
        ? (locations?.find((l) => l.available) ?? locations?.[0])
        : undefined))
  const locId = location?.id ?? 0
  const source: Source = remoteName
    ? { remote: remoteName }
    : { location: locId }
  const key = sourceKey(source)
  // What the toolbar shows for the current location or remote.
  const place = remote
    ? { name: remote.name, available: true, writable: true }
    : location
      ? {
          ...location,
          name: locationLabel(location, user.id, t("view.myFiles")),
        }
      : undefined

  const load = React.useCallback(async () => {
    const current = sourceFromKey(key)
    if (!isRemote(current) && !current.location) return
    const { data, error, response } = isRemote(current)
      ? await api.GET("/api/cloud/files/list", {
          params: { query: { remote: current.remote, path } },
        })
      : await api.GET("/api/files/list", {
          params: { query: { location: current.location, path } },
        })
    if (data) setList({ status: "ok", data })
    else
      setList({
        status: "error",
        error: errorMessage(error),
        code: response.status,
      })
  }, [key, path])

  React.useEffect(() => {
    setList({ status: "loading" })
    setSelected(new Set())
    void load()
  }, [load])

  const uploads = useUploads((src, folder) => {
    if (sameSource(src, source) && folder === path) void load()
  })

  const go = (target: string, to: Source = source) =>
    router.push(folderHref(to, target))

  const entries =
    list.status === "ok"
      ? list.data.entries.filter((e) => showHidden || !e.hidden)
      : []
  const chosen = entries.filter((e) => selected.has(e.path))
  const allChosen = entries.length > 0 && chosen.length === entries.length

  function toggle(entryPath: string, on: boolean) {
    setSelected((s) => {
      const next = new Set(s)
      if (on) next.add(entryPath)
      else next.delete(entryPath)
      return next
    })
  }

  function open(entry: FileEntry) {
    if (entry.kind === "dir") go(entry.path)
    else setPreview(entry)
  }

  function startUpload(files: FileList | File[] | null) {
    if (!files || !place) return
    const all = Array.from(files)
    if (all.length) uploads.add(all, source, path)
  }

  async function submitName(name: string): Promise<string | null> {
    if (!naming) return null
    const result = isRemote(source)
      ? naming.kind === "folder"
        ? await api.POST("/api/cloud/files/folder", {
            body: { remote: source.remote, path, name },
          })
        : await api.POST("/api/cloud/files/rename", {
            body: { remote: source.remote, path: naming.entry.path, name },
          })
      : naming.kind === "folder"
        ? await api.POST("/api/files/folder", {
            body: { location: locId, path, name },
          })
        : await api.POST("/api/files/rename", {
            body: { location: locId, path: naming.entry.path, name },
          })
    if (!result.data) return errorMessage(result.error)
    setNaming(null)
    void load()
    return null
  }

  async function remove(paths: string[], permanent: boolean) {
    setDeleting(null)
    const { data, error } = isRemote(source)
      ? await api.POST("/api/cloud/files/delete", {
          body: { remote: source.remote, paths },
        })
      : await api.POST("/api/files/delete", {
          body: { location: locId, paths, permanent },
        })
    void load()
    if (!data) {
      toast.add({
        type: "error",
        title: t("view.deleteFailed"),
        description: errorMessage(error),
      })
      return
    }
    if (data.deleted.length) {
      toast.add({
        type: "success",
        title:
          data.deleted.length === 1
            ? t("view.deletedOne", { name: data.deleted[0]!.split("/").pop() })
            : t("view.deletedMany", { count: data.deleted.length }),
      })
    }
    for (const failed of data.errors) {
      toast.add({
        type: "error",
        title: t("view.deleteItemFailed", {
          name: failed.path.split("/").pop(),
        }),
        description: failed.error,
      })
    }
  }

  async function downloadZip(paths: string[]) {
    const { data, error } = await api.POST("/api/files/zip", {
      body: { location: locId, paths },
    })
    if (!data) {
      // The folder may have changed under the selection.
      void load()
      toast.add({
        type: "error",
        title: t("view.downloadFailed"),
        description: errorMessage(error),
      })
      return
    }
    const link = document.createElement("a")
    link.href = zipUrl(data.token)
    link.download = ""
    link.click()
  }

  async function startTransfer(start: TransferStart) {
    setTransfer(null)
    const { data, error } =
      start.kind === "files"
        ? await api.POST("/api/files/transfer", { body: start.body })
        : await api.POST("/api/cloud/transfer", { body: start.body })
    if (data) setJob(data)
    else
      toast.add({
        type: "error",
        title:
          start.body.op === "copy"
            ? t("view.copyFailed")
            : t("view.moveFailed"),
        description: errorMessage(error),
      })
  }

  if (locations === null || (remoteName && remotes === null)) {
    return <Skeleton className="h-96 w-full" />
  }

  if (remoteName && !remote) {
    return (
      <Empty className="border">
        <EmptyHeader>
          <EmptyMedia variant="icon">
            <CloudIcon />
          </EmptyMedia>
          <EmptyTitle>{t("view.noRemoteTitle")}</EmptyTitle>
          <EmptyDescription>
            {t("view.noRemoteDescription", { name: `${remoteName}` })}
          </EmptyDescription>
        </EmptyHeader>
        <EmptyContent>
          <Button render={<Link href="/cloud/" />} nativeButton={false}>
            {t("view.goToCloud")}
          </Button>
        </EmptyContent>
      </Empty>
    )
  }

  if (!place) {
    return (
      <>
        <Empty className="border">
          <EmptyHeader>
            <EmptyMedia variant="icon">
              <HardDriveIcon />
            </EmptyMedia>
            <EmptyTitle>
              {locations.length
                ? t("view.noSuchLocation")
                : t("view.noLocations")}
            </EmptyTitle>
            <EmptyDescription>{t("view.locationsHint")}</EmptyDescription>
          </EmptyHeader>
          <EmptyContent>
            {locations.length ? (
              <Button render={<Link href="/files/" />} nativeButton={false}>
                {t("view.goTo", {
                  name: locationLabel(
                    locations[0]!,
                    user.id,
                    t("view.myFiles")
                  ),
                })}
              </Button>
            ) : user.is_admin ? (
              <Button onClick={() => setLocationsOpen(true)}>
                {t("view.addLocation")}
              </Button>
            ) : null}
          </EmptyContent>
        </Empty>
        <LocationsDialog
          open={locationsOpen}
          locations={locations}
          onOpenChange={setLocationsOpen}
          onChanged={loadLocations}
        />
      </>
    )
  }

  const crumbs = path ? path.split("/") : []
  const localItems = locations.map((l) => ({
    value: sourceKey({ location: l.id }),
    label: locationLabel(l, user.id, t("view.myFiles")),
  }))
  const remoteItems = (remotes ?? []).map((r) => ({
    value: sourceKey({ remote: r.name }),
    label: r.name,
  }))
  const onRemote = isRemote(source)
  const readOnly = !place.writable

  const rowMenu = (entry: FileEntry) => (
    <DropdownMenu>
      <DropdownMenuTrigger render={<Button variant="ghost" size="icon" />}>
        <EllipsisVerticalIcon />
        <span className="sr-only">
          {t("view.actionsFor", { name: entry.name })}
        </span>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="min-w-40">
        <DropdownMenuGroup>
          <DropdownMenuItem onClick={() => open(entry)}>
            {entry.kind === "dir" ? <FolderOpenIcon /> : <EyeIcon />}
            {t("view.open")}
          </DropdownMenuItem>
          {onRemote && entry.kind === "dir" ? null : (
            <DropdownMenuItem
              render={<a href={downloadUrl(source, entry.path)} download />}
            >
              <DownloadIcon />
              {entry.kind === "dir"
                ? t("view.downloadZip")
                : t("view.download")}
            </DropdownMenuItem>
          )}
          {onRemote ? null : (
            <DropdownMenuItem
              disabled={entry.kind === "other"}
              onClick={() =>
                setSharing({
                  location: locId,
                  path: entry.path,
                  name: entry.name,
                  kind: entry.kind,
                })
              }
            >
              <Share2Icon />
              {t("view.share")}
            </DropdownMenuItem>
          )}
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        <DropdownMenuGroup>
          <DropdownMenuItem
            disabled={readOnly}
            onClick={() => setNaming({ kind: "rename", entry })}
          >
            <PencilIcon />
            {t("view.rename")}
          </DropdownMenuItem>
          <DropdownMenuItem
            onClick={() =>
              setTransfer({ op: "copy", source, paths: [entry.path] })
            }
          >
            <CopyIcon />
            {t("view.copyTo")}
          </DropdownMenuItem>
          <DropdownMenuItem
            disabled={readOnly}
            onClick={() =>
              setTransfer({ op: "move", source, paths: [entry.path] })
            }
          >
            <FolderInputIcon />
            {t("view.moveTo")}
          </DropdownMenuItem>
        </DropdownMenuGroup>
        <DropdownMenuSeparator />
        <DropdownMenuGroup>
          <DropdownMenuItem
            variant="destructive"
            disabled={readOnly}
            onClick={() => setDeleting([entry.path])}
          >
            <Trash2Icon />
            {t("view.delete")}
          </DropdownMenuItem>
        </DropdownMenuGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  )

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center gap-2">
        <Select
          items={[...localItems, ...remoteItems]}
          value={key}
          onValueChange={(v) => v && go("", sourceFromKey(v))}
        >
          <SelectTrigger
            className="w-full sm:w-56"
            aria-label={t("view.location")}
          >
            {onRemote ? <CloudIcon /> : <HardDriveIcon />}
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectGroup>
              {remoteItems.length ? (
                <SelectLabel>{t("view.locations")}</SelectLabel>
              ) : null}
              {localItems.map((item) => (
                <SelectItem key={item.value} value={item.value}>
                  {item.label}
                </SelectItem>
              ))}
            </SelectGroup>
            {remoteItems.length ? (
              <SelectGroup>
                <SelectLabel>{t("view.cloud")}</SelectLabel>
                {remoteItems.map((item) => (
                  <SelectItem key={item.value} value={item.value}>
                    {item.label}
                  </SelectItem>
                ))}
              </SelectGroup>
            ) : null}
          </SelectContent>
        </Select>
        {user.is_admin ? (
          <Button
            variant="outline"
            size="icon"
            aria-label={t("view.manageLocations")}
            onClick={() => setLocationsOpen(true)}
          >
            <Settings2Icon />
          </Button>
        ) : null}
        {onRemote ? (
          <Badge variant="outline">{remote?.description}</Badge>
        ) : !place.available ? (
          <Badge variant="destructive">{t("view.missing")}</Badge>
        ) : readOnly ? (
          <Badge variant="secondary">{t("view.readOnly")}</Badge>
        ) : null}
        <div className="ml-auto flex flex-wrap items-center gap-2">
          <Toggle
            variant="outline"
            pressed={showHidden}
            onPressedChange={(on) => {
              setShowHidden(on)
              try {
                localStorage.setItem(HIDDEN_KEY, on ? "1" : "0")
              } catch {
                // Storage can be blocked; the toggle still works for this visit.
              }
            }}
            aria-label={t("view.showHidden")}
          >
            <EyeIcon />
            <span className="hidden sm:inline">{t("view.hidden")}</span>
          </Toggle>
          <Button
            variant="outline"
            disabled={!place.available}
            onClick={() =>
              setSharing(
                onRemote
                  ? {
                      location: 0,
                      remote: remoteName ?? undefined,
                      path,
                      name: path.split("/").pop() || place.name,
                      kind: "dir",
                    }
                  : {
                      location: locId,
                      path,
                      name: path.split("/").pop() || place.name,
                      kind: "dir",
                    }
              )
            }
            aria-label={t("view.shareFolder")}
          >
            <Share2Icon />
            <span className="hidden sm:inline">{t("view.shareFolder")}</span>
          </Button>
          <Button
            variant="outline"
            render={<Link href="/files/shares/" />}
            nativeButton={false}
            aria-label={t("view.shareLinks")}
          >
            <Share2Icon />
            <span className="hidden sm:inline">{t("view.links")}</span>
          </Button>
          <Button
            variant="outline"
            size="icon"
            aria-label={t("view.refresh")}
            onClick={() => void load()}
          >
            <RefreshCwIcon />
          </Button>
          <Button
            variant="outline"
            disabled={readOnly || list.status !== "ok"}
            onClick={() => setNaming({ kind: "folder" })}
            aria-label={t("view.newFolder")}
          >
            <FolderPlusIcon />
            <span className="hidden sm:inline">{t("view.newFolder")}</span>
          </Button>
          <Button
            disabled={readOnly || list.status !== "ok"}
            onClick={() => fileInput.current?.click()}
          >
            <UploadIcon />
            {t("view.upload")}
          </Button>
          <input
            ref={fileInput}
            type="file"
            multiple
            hidden
            onChange={(e) => {
              startUpload(e.target.files)
              e.target.value = ""
            }}
          />
        </div>
      </div>

      <Breadcrumb>
        <BreadcrumbList>
          <BreadcrumbItem>
            {crumbs.length ? (
              <BreadcrumbLink render={<Link href={folderHref(source, "")} />}>
                {place.name}
              </BreadcrumbLink>
            ) : (
              <BreadcrumbPage>{place.name}</BreadcrumbPage>
            )}
          </BreadcrumbItem>
          {crumbs.map((name, i) => {
            const target = crumbs.slice(0, i + 1).join("/")
            const last = i === crumbs.length - 1
            return (
              <React.Fragment key={target}>
                <BreadcrumbSeparator />
                <BreadcrumbItem className="min-w-0">
                  {last ? (
                    <BreadcrumbPage className="truncate">{name}</BreadcrumbPage>
                  ) : (
                    <BreadcrumbLink
                      className="truncate"
                      render={<Link href={folderHref(source, target)} />}
                    >
                      {name}
                    </BreadcrumbLink>
                  )}
                </BreadcrumbItem>
              </React.Fragment>
            )
          })}
        </BreadcrumbList>
      </Breadcrumb>

      {chosen.length ? (
        <div className="flex flex-wrap items-center gap-2 rounded-lg border bg-muted/50 px-3 py-2">
          <span className="text-sm font-medium">
            {t("view.selected", { count: chosen.length })}
          </span>
          <div className="ml-auto flex flex-wrap gap-2">
            {chosen.length === 1 && !(onRemote && chosen[0]!.kind === "dir") ? (
              <Button
                variant="outline"
                size="sm"
                nativeButton={false}
                render={
                  <a href={downloadUrl(source, chosen[0]!.path)} download />
                }
              >
                <DownloadIcon />
                {t("view.download")}
              </Button>
            ) : null}
            {chosen.length > 1 && !onRemote ? (
              <Button
                variant="outline"
                size="sm"
                onClick={() => void downloadZip(chosen.map((e) => e.path))}
              >
                <DownloadIcon />
                {t("view.downloadZip")}
              </Button>
            ) : null}
            <Button
              variant="outline"
              size="sm"
              onClick={() =>
                setTransfer({
                  op: "copy",
                  source,
                  paths: chosen.map((e) => e.path),
                })
              }
            >
              <CopyIcon />
              {t("view.copy")}
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={readOnly}
              onClick={() =>
                setTransfer({
                  op: "move",
                  source,
                  paths: chosen.map((e) => e.path),
                })
              }
            >
              <FolderInputIcon />
              {t("view.move")}
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={readOnly}
              onClick={() => setDeleting(chosen.map((e) => e.path))}
            >
              <Trash2Icon />
              {t("view.delete")}
            </Button>
            <Button
              variant="ghost"
              size="icon-sm"
              aria-label={t("view.clearSelection")}
              onClick={() => setSelected(new Set())}
            >
              <XIcon />
            </Button>
          </div>
        </div>
      ) : null}

      <div
        className={cn(
          "relative rounded-lg border",
          dragging && "border-primary ring-3 ring-primary/30"
        )}
        onDragOver={(e) => {
          if (readOnly || !e.dataTransfer.types.includes("Files")) return
          e.preventDefault()
          setDragging(true)
        }}
        onDragLeave={(e) => {
          if (!e.currentTarget.contains(e.relatedTarget as Node))
            setDragging(false)
        }}
        onDrop={(e) => {
          e.preventDefault()
          setDragging(false)
          if (!readOnly) startUpload(e.dataTransfer.files)
        }}
      >
        {dragging ? (
          <div className="pointer-events-none absolute inset-0 z-10 flex items-center justify-center rounded-lg bg-background/80 text-sm font-medium">
            {t("view.dropToUpload", {
              name: path.split("/").pop() || place.name,
            })}
          </div>
        ) : null}
        {list.status === "loading" ? (
          <div className="flex flex-col gap-2 p-4">
            <Skeleton className="h-8 w-full" />
            <Skeleton className="h-8 w-full" />
            <Skeleton className="h-8 w-2/3" />
          </div>
        ) : list.status === "error" ? (
          <div className="p-4">
            <Alert variant="destructive">
              <AlertTitle>
                {list.code === 404
                  ? t("view.notFound")
                  : t("view.cantOpenFolder")}
              </AlertTitle>
              <AlertDescription>
                {list.error}
                {path ? (
                  <Button
                    variant="link"
                    className="h-auto p-0"
                    render={<Link href={folderHref(source, "")} />}
                    nativeButton={false}
                  >
                    {t("view.backTo", { name: place.name })}
                  </Button>
                ) : null}
              </AlertDescription>
            </Alert>
          </div>
        ) : entries.length === 0 ? (
          <Empty>
            <EmptyHeader>
              <EmptyMedia variant="icon">
                <FolderOpenIcon />
              </EmptyMedia>
              <EmptyTitle>{t("view.emptyTitle")}</EmptyTitle>
              <EmptyDescription>
                {readOnly ? t("view.emptyReadOnly") : t("view.emptyWritable")}
              </EmptyDescription>
            </EmptyHeader>
          </Empty>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="w-10">
                  <Checkbox
                    aria-label={t("view.selectAll")}
                    checked={allChosen}
                    indeterminate={chosen.length > 0 && !allChosen}
                    onCheckedChange={(on) =>
                      setSelected(
                        on ? new Set(entries.map((e) => e.path)) : new Set()
                      )
                    }
                  />
                </TableHead>
                <TableHead>{t("view.columnName")}</TableHead>
                <TableHead className="hidden w-28 text-right sm:table-cell">
                  {t("view.columnSize")}
                </TableHead>
                <TableHead className="hidden w-44 md:table-cell">
                  {t("view.columnModified")}
                </TableHead>
                <TableHead className="w-12">
                  <span className="sr-only">{t("view.columnActions")}</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {entries.map((entry) => {
                const Icon = iconOf(entry)
                return (
                  <TableRow
                    key={entry.path}
                    data-state={
                      selected.has(entry.path) ? "selected" : undefined
                    }
                  >
                    <TableCell>
                      <Checkbox
                        aria-label={t("view.selectEntry", { name: entry.name })}
                        checked={selected.has(entry.path)}
                        onCheckedChange={(on) =>
                          toggle(entry.path, on === true)
                        }
                      />
                    </TableCell>
                    <TableCell className="max-w-0">
                      <button
                        type="button"
                        className={cn(
                          "flex w-full min-w-0 items-center gap-2 text-left hover:underline",
                          entry.hidden && "text-muted-foreground"
                        )}
                        onClick={() => open(entry)}
                      >
                        <Icon
                          className={cn(
                            "size-4 shrink-0",
                            entry.kind === "dir"
                              ? "text-primary"
                              : "text-muted-foreground"
                          )}
                        />
                        <span className="truncate">{entry.name}</span>
                        {entry.is_link ? (
                          <Badge variant="outline" className="shrink-0">
                            {t("view.link")}
                          </Badge>
                        ) : null}
                      </button>
                    </TableCell>
                    <TableCell className="hidden text-right text-muted-foreground tabular-nums sm:table-cell">
                      {entry.size != null ? formatBytes(entry.size) : "—"}
                    </TableCell>
                    <TableCell className="hidden text-muted-foreground md:table-cell">
                      {formatModified(entry.modified)}
                    </TableCell>
                    <TableCell>{rowMenu(entry)}</TableCell>
                  </TableRow>
                )
              })}
            </TableBody>
          </Table>
        )}
        {list.status === "ok" && list.data.truncated ? (
          <p className="border-t p-3 text-sm text-muted-foreground">
            {t("view.truncated", {
              count: list.data.entries.length,
              n: list.data.entries.length.toLocaleString(currentLocale()),
            })}
          </p>
        ) : null}
      </div>

      <NameDialog
        title={
          naming?.kind === "folder"
            ? t("view.newFolder")
            : naming?.kind === "rename"
              ? t("view.renameTitle", { name: naming.entry.name })
              : null
        }
        action={naming?.kind === "folder" ? t("view.create") : t("view.rename")}
        initial={naming?.kind === "rename" ? naming.entry.name : ""}
        onClose={() => setNaming(null)}
        onSubmit={submitName}
      />
      <DeleteDialog
        names={deleting?.map((p) => p.split("/").pop() ?? p) ?? null}
        remote={onRemote}
        onClose={() => setDeleting(null)}
        onConfirm={(permanent) => deleting && void remove(deleting, permanent)}
      />
      <TransferDialog
        request={transfer}
        locations={locations.filter((l) => l.available)}
        remotes={remotes ?? []}
        onClose={() => setTransfer(null)}
        onStart={startTransfer}
      />
      <JobDialog
        job={job}
        onClose={() => setJob(null)}
        onFinished={() => {
          setSelected(new Set())
          void load()
        }}
      />
      <FilePreview
        source={source}
        // The listing's copy, so the size follows a save.
        entry={
          (preview && entries.find((e) => e.path === preview.path)) ?? preview
        }
        onClose={() => setPreview(null)}
        onSaved={() => void load()}
      />
      <LocationsDialog
        open={locationsOpen}
        locations={locations}
        onOpenChange={setLocationsOpen}
        onChanged={loadLocations}
      />
      <ShareDialog target={sharing} onClose={() => setSharing(null)} />
      <UploadsPanel
        uploads={uploads.uploads}
        onCancel={uploads.cancel}
        onRetry={uploads.retry}
        onClear={uploads.clear}
      />
    </div>
  )
}
