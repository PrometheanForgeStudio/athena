"use client"

import * as React from "react"
import Link from "next/link"
import {
  CloudIcon,
  DownloadIcon,
  EllipsisVerticalIcon,
  FolderOpenIcon,
  PencilIcon,
  PlusIcon,
  RefreshCwIcon,
  RefreshCcwDotIcon,
  Trash2Icon,
} from "lucide-react"
import { useTranslation } from "react-i18next"

import { api, errorMessage, type Schemas } from "@workspace/api-client"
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
import { Skeleton } from "@workspace/ui/components/skeleton"
import { Spinner } from "@workspace/ui/components/spinner"
import { toast } from "@workspace/ui/components/toast"

import { useAuth } from "@/components/auth-provider"
import {
  useCapabilities,
  useCapability,
} from "@/components/capabilities-provider"
import { useRouter } from "next/navigation"
import {
  RemoteDialog,
  type RemoteEditing,
} from "@/components/cloud/remote-dialog"
import { SyncDialog } from "@/components/cloud/sync-dialog"
import { useRemotes } from "@/components/cloud/use-remotes"
import { folderHref, type Location } from "@/components/files/file-utils"
import { JobDialog } from "@/components/job-dialog"

type Job = Schemas["JobOut"]

/** End with a full stop: details come from the server without one. */
function sentence(text: string): string {
  return /[.!?]$/.test(text) ? text : `${text}.`
}

function NoRclone({ detail }: { detail?: string | null }) {
  const { t } = useTranslation("cloud")
  const { refresh, refreshing } = useCapabilities()
  const [job, setJob] = React.useState<Schemas["JobOut"] | null>(null)
  const [error, setError] = React.useState<string | null>(null)
  const [starting, setStarting] = React.useState(false)

  async function install() {
    setStarting(true)
    const { data, error: err } = await api.POST("/api/cloud/install")
    setStarting(false)
    setError(data ? null : errorMessage(err))
    if (data) setJob(data)
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2">
          <CloudIcon className="size-4 text-muted-foreground" />
          {t("noRclone.title")}
        </CardTitle>
        <CardDescription>
          {t("noRclone.description", {
            detail: sentence(detail ?? t("noRclone.missing")),
          })}
        </CardDescription>
      </CardHeader>
      {error ? (
        <CardContent>
          <p className="text-sm text-destructive">{error}</p>
        </CardContent>
      ) : null}
      <CardFooter className="flex flex-wrap gap-2">
        <Button size="sm" onClick={() => void install()} disabled={starting}>
          <DownloadIcon data-icon="inline-start" />
          {t("noRclone.installButton")}
        </Button>
        <Button
          variant="outline"
          size="sm"
          onClick={refresh}
          disabled={refreshing}
        >
          {refreshing ? (
            <Spinner data-icon="inline-start" />
          ) : (
            <RefreshCwIcon data-icon="inline-start" />
          )}
          {t("noRclone.redetect")}
        </Button>
      </CardFooter>
      <JobDialog
        job={job}
        onClose={() => setJob(null)}
        onFinished={() => void refresh()}
        // Closed early, nothing would re-detect rclone once it's installed.
        keepOpen
      />
    </Card>
  )
}

/** One cloud remote (rclone): name, storage type and actions. */
function RemoteCard({
  remote,
  admin,
  onEdit,
  onRemove,
}: {
  remote: Schemas["RemoteOut"]
  admin: boolean
  onEdit: () => void
  onRemove: (name: string) => void
}) {
  const { t } = useTranslation("cloud")
  const router = useRouter()
  const browseHref = folderHref({ remote: remote.name }, "")

  return (
    <Card key={remote.name} className="flex flex-col gap-0">
      <CardHeader className="flex flex-row items-center justify-between gap-2 py-3">
        <Link
          href={browseHref}
          className="flex min-w-0 items-center gap-2 hover:underline"
        >
          <CloudIcon className="size-4 shrink-0 text-primary" />
          <span className="truncate font-medium">{remote.name}</span>
        </Link>
        <DropdownMenu>
          <DropdownMenuTrigger render={<Button variant="ghost" size="icon" />}>
            <EllipsisVerticalIcon />
            <span className="sr-only">
              {t("remote.actions", { name: remote.name })}
            </span>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end" className="min-w-40">
            <DropdownMenuGroup>
              <DropdownMenuItem render={<Link href={browseHref} />}>
                <FolderOpenIcon />
                {t("remote.browse")}
              </DropdownMenuItem>
              {admin ? (
                <DropdownMenuItem onClick={onEdit}>
                  <PencilIcon />
                  {t("remote.edit")}
                </DropdownMenuItem>
              ) : null}
            </DropdownMenuGroup>
            {admin ? (
              <>
                <DropdownMenuSeparator />
                <DropdownMenuGroup>
                  <DropdownMenuItem
                    variant="destructive"
                    onClick={() => onRemove(remote.name)}
                  >
                    <Trash2Icon />
                    {t("remove")}
                  </DropdownMenuItem>
                </DropdownMenuGroup>
              </>
            ) : null}
          </DropdownMenuContent>
        </DropdownMenu>
      </CardHeader>
      {remote.description ? (
        <CardContent className="pb-3">
          <p className="text-sm text-muted-foreground">{remote.description}</p>
        </CardContent>
      ) : null}
      <CardFooter>
        <Button onClick={() => void router.push(browseHref)} className="w-full">
          <FolderOpenIcon className="mr-2" />
          {t("remote.browseFiles")}
        </Button>
      </CardFooter>
    </Card>
  )
}

/** Cloud remotes (rclone): add, edit, remove, browse in Files, and sync folders. */
export function CloudView() {
  const { t } = useTranslation("cloud")
  const { user } = useAuth()
  const capability = useCapability("cloud.rclone")
  const { remotes, error, reload } = useRemotes()
  const [editing, setEditing] = React.useState<RemoteEditing>(null)
  const [removing, setRemoving] = React.useState<string | null>(null)
  const [syncing, setSyncing] = React.useState(false)
  const [job, setJob] = React.useState<Job | null>(null)
  const [locations, setLocations] = React.useState<Location[]>([])

  React.useEffect(() => {
    void api
      .GET("/api/files/locations")
      .then(({ data }) => setLocations((data ?? []).filter((l) => l.available)))
  }, [])

  if (capability === undefined) return <Skeleton className="h-64 w-full" />
  if (capability.status !== "ready")
    return <NoRclone detail={capability.detail} />

  async function remove(name: string) {
    setRemoving(null)
    const { error } = await api.DELETE("/api/cloud/remotes/{name}", {
      params: { path: { name } },
    })
    void reload()
    if (error)
      toast.add({
        type: "error",
        title: t("view.removeFailed", { name }),
        description: errorMessage(error),
      })
    else toast.add({ type: "success", title: t("view.removed", { name }) })
  }

  const admin = user.is_admin
  const list = remotes ?? []

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm text-muted-foreground">
          {capability.detail ?? "rclone"}
        </p>
        <div className="ml-auto flex flex-wrap gap-2">
          <Button
            variant="outline"
            size="icon"
            aria-label={t("view.refresh")}
            onClick={() => void reload()}
          >
            <RefreshCwIcon />
          </Button>
          <Button
            variant="outline"
            disabled={!list.length && !locations.length}
            onClick={() => setSyncing(true)}
          >
            <RefreshCcwDotIcon />
            {t("view.syncFolders")}
          </Button>
          {admin ? (
            <Button onClick={() => setEditing({ name: null })}>
              <PlusIcon />
              {t("view.addRemote")}
            </Button>
          ) : null}
        </div>
      </div>

      {remotes === null ? (
        <Skeleton className="h-40 w-full" />
      ) : error ? (
        <Empty className="border">
          <EmptyHeader>
            <EmptyTitle>{t("view.cantReach")}</EmptyTitle>
            <EmptyDescription>{error}</EmptyDescription>
          </EmptyHeader>
        </Empty>
      ) : list.length === 0 ? (
        <Empty className="border">
          <EmptyHeader>
            <EmptyMedia variant="icon">
              <CloudIcon />
            </EmptyMedia>
            <EmptyTitle>{t("view.empty.title")}</EmptyTitle>
            <EmptyDescription>
              {t("view.empty.description")}
            </EmptyDescription>
          </EmptyHeader>
          {admin ? (
            <EmptyContent>
              <Button onClick={() => setEditing({ name: null })}>
                <PlusIcon />
                {t("view.addRemote")}
              </Button>
            </EmptyContent>
          ) : null}
        </Empty>
      ) : (
        <div className="grid gap-4 md:grid-cols-2 lg:grid-cols-3">
          {list.map((remote) => (
            <RemoteCard
              key={remote.name}
              remote={remote}
              admin={admin}
              onEdit={() => setEditing({ name: remote.name })}
              onRemove={(name) => setRemoving(name)}
            />
          ))}
        </div>
      )}

      <RemoteDialog
        editing={editing}
        onClose={() => setEditing(null)}
        onSaved={() => void reload()}
      />
      <AlertDialog
        open={removing !== null}
        onOpenChange={(o) => !o && setRemoving(null)}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {t("view.removeTitle", { name: removing ?? "" })}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {t("view.removeDescription")}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("cancel")}</AlertDialogCancel>
            <AlertDialogAction
              variant="destructive"
              onClick={() => removing && void remove(removing)}
            >
              {t("remove")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
      <SyncDialog
        open={syncing}
        locations={locations}
        remotes={list}
        onClose={() => setSyncing(false)}
        onStarted={setJob}
      />
      <JobDialog job={job} onClose={() => setJob(null)} />
    </div>
  )
}
