'use client'

import { useEffect, useRef, useState } from 'react'
import { useTranslations, useLocale } from 'next-intl'
import DocumentTypesManager from '@/components/school/DocumentTypesManager'
import { apiFetch, ApiError } from '@/lib/api/client'
import { SCHOOL_NAV, orderNav, NAV_ORDER_EVENT } from '@/lib/school-nav'
import { COURSE_LANGUAGES as LANGUAGES } from '@/lib/languages'
import { localizedName, type TranslatedNames } from '@/lib/localized-name'
import { formatDateWeekday } from '@/lib/format-date'

type Settings = {
  cancellation_policy_hours: number
  show_teacher_to_students: boolean
  /** "N posti disponibili" sulla card di prenotazione e sulla bacheca pubblica */
  show_available_spots_to_students: boolean
  free_first_lesson: boolean
  min_booking_notice_hours: number
  language: string
  /** Documento obbligatorio scaduto o mancante: bloccare la prenotazione */
  block_booking_on_documents: boolean
  nav_order?: string[]
}

type Closure = {
  id: string
  date: string
  end_date: string | null
  /** This form writes whole days only; `partial` comes from the Django admin. */
  type?: 'full_day' | 'partial'
  notes: string | null
  /** The packages valid during these days get them back as open days
   *  (students/extensions.py); `extended_count` = how many carry them now. */
  extends_packages: boolean
  extended_count: number
  /** Catalog packages this closure leaves alone (unticked in the form). */
  excluded_packages: string[]
  /** Courses whose lessons go on during the closure: bookable and schedulable
   *  on these days, while every other lesson of the school is blocked. */
  open_courses: string[]
}

/** A course as the closure form lists it (GET /school/closures/form-options/). */
type ClosureCourse = {
  id: string
  name: string
  is_online: boolean
  is_special_event: boolean
  /** The name to show when the course has none of its own */
  lesson_type: TranslatedNames
}

/** `coverage`: for each catalog package, the listed courses it can book (the
 *  booking engine's own rule, computed server-side). */
type ClosureFormOptions = { courses: ClosureCourse[]; coverage: Record<string, string[]> }

/** What the courses that go on mean for a package: every course it can book
 *  goes on, none does, some do. `null`: it books none of the listed courses. */
type PackageFate = 'continues' | 'stops' | 'mixed' | null

function packageFate(covered: string[] | undefined, openCourses: string[]): PackageFate {
  if (!covered || covered.length === 0) return null
  const open = covered.filter((id) => openCourses.includes(id)).length
  return open === 0 ? 'stops' : open === covered.length ? 'continues' : 'mixed'
}

/** The packages the form proposes to leave out of the days given back: the
 *  ones flagged so in the package form, and the ones whose courses all go on
 *  (nothing is lost to the closure). A package the school ticked or unticked
 *  by hand keeps the school's choice, and so does one a saved closure leaves
 *  out that the form cannot show (HQ's). */
function proposedExclusions(
  packages: ClosurePackage[], coverage: Record<string, string[]>, openCourses: string[],
  current: string[], touched: string[],
): string[] {
  const shown = packages.filter((p) => touched.includes(p.id)
    ? current.includes(p.id)
    : !p.extended_by_closures || packageFate(coverage[p.id], openCourses) === 'continues',
  ).map((p) => p.id)
  return [...shown, ...current.filter((id) => !packages.some((p) => p.id === id))]
}

const EMPTY_CLOSURE = {
  date: '', end_date: '', notes: '', extends_packages: false, excluded_packages: [] as string[],
  // "Some courses go on" and which ones; the packages ticked or unticked by hand
  some_courses_open: false, open_courses: [] as string[], touched_packages: [] as string[],
}

/** A catalog package as the closure form lists it (GET /school/packages/). */
type ClosurePackage = TranslatedNames & {
  id: string
  active: boolean
  is_drop_in: boolean
  event: string | null
  /** The form's proposal: off → unticked (a Zoom package, PACKAGE_EXTENSIONS.md §1). */
  extended_by_closures: boolean
}

/** Calendar days a closure spans, both ends included: the days it gives back. */
function closureDays(c: { date: string; end_date: string | null }): number {
  const a = new Date(c.date + 'T12:00:00').getTime()
  const b = new Date((c.end_date || c.date) + 'T12:00:00').getTime()
  return Math.max(1, Math.round((b - a) / 86_400_000) + 1)
}

function fmtDate(iso: string, uiLocale: string) {
  return formatDateWeekday(iso, uiLocale)
}

/** "Mon 23-12-2026 → Sun 10-01-2027", or the one day. */
function closureSpan(c: { date: string; end_date: string | null }, uiLocale: string): string {
  return c.end_date && c.end_date !== c.date
    ? `${fmtDate(c.date, uiLocale)} → ${fmtDate(c.end_date, uiLocale)}`
    : fmtDate(c.date, uiLocale)
}

const sameIds = (a: string[], b: string[]) => a.length === b.length && a.every((id) => b.includes(id))

export default function SchoolSettingsPage() {
  const t = useTranslations('school.settings')
  const tNav = useTranslations('nav.school')
  // Menu order: the sidebar sections, as the school wants them (School.nav_order)
  const [navOrder, setNavOrder] = useState<string[]>(SCHOOL_NAV.map(n => n.key))
  const [navSaving, setNavSaving] = useState(false)
  const [navSaved, setNavSaved] = useState(false)
  const [navError, setNavError] = useState(false)
  const uiLocale = useLocale()
  const [settings, setSettings] = useState<Settings>({
    cancellation_policy_hours: 24,
    free_first_lesson: false,
    min_booking_notice_hours: 2,
    language: 'it',
    show_teacher_to_students: true,
    show_available_spots_to_students: true,
    block_booking_on_documents: false,
  })
  const [loading, setLoading] = useState(true)
  const [saving, setSaving] = useState(false)
  const [saved, setSaved] = useState(false)
  const [saveError, setSaveError] = useState(false)

  // Closure days
  const [closures, setClosures] = useState<Closure[]>([])
  const [newClosure, setNewClosure] = useState(EMPTY_CLOSURE)
  // The school's catalog, for the "which packages" list of a closure that gives days back
  const [closurePackages, setClosurePackages] = useState<ClosurePackage[]>([])
  // False when the catalog could not be read (a role without that section, a
  // failed request): the form then has no list to show and sends none
  const [closurePackagesLoaded, setClosurePackagesLoaded] = useState(true)
  // The school's courses, for "which courses go on", and what each package can book
  const [closureOptions, setClosureOptions] = useState<ClosureFormOptions>({ courses: [], coverage: {} })
  const [addingClosure, setAddingClosure] = useState(false)
  // The saved closure the form is rewriting ("Edit" on its row), or none: a new one
  const [editingClosure, setEditingClosure] = useState<Closure | null>(null)
  const closureFormRef = useRef<HTMLDivElement>(null)
  // The latest request for the form's options: an answer that arrives after
  // the dates have changed again is dropped
  const optionsRequest = useRef(0)
  const [closureError, setClosureError] = useState<string | null>(null)
  // "N packages extended" after a closure that gives its days back is saved
  const [closureNotice, setClosureNotice] = useState<number | null>(null)

  useEffect(() => {
    async function load() {
      const [school, cls, pkgs, options] = await Promise.all([
        apiFetch<Settings>('/school/profile/').catch(() => null),
        apiFetch<Closure[]>('/school/closures/').catch(() => []),
        apiFetch<ClosurePackage[]>('/school/packages/').catch(() => null),
        apiFetch<ClosureFormOptions>('/school/closures/form-options/').catch(() => ({ courses: [], coverage: {} })),
      ])
      setClosureOptions({ courses: options.courses ?? [], coverage: options.coverage ?? {} })
      // Drop-ins and event tickets expire with their lesson: never extended, never
      // listed. Deactivated packages stay: students still hold valid purchases.
      setClosurePackagesLoaded(pkgs !== null)
      setClosurePackages((pkgs ?? []).filter((p) => !p.is_drop_in && !p.event))
      if (school) {
        setSettings({
          cancellation_policy_hours: school.cancellation_policy_hours ?? 24,
          free_first_lesson: school.free_first_lesson ?? false,
          min_booking_notice_hours: school.min_booking_notice_hours ?? 2,
          language: school.language ?? 'it',
          show_teacher_to_students: school.show_teacher_to_students ?? true,
          show_available_spots_to_students: school.show_available_spots_to_students ?? true,
          block_booking_on_documents: school.block_booking_on_documents ?? false,
        })
      }
      if (school) setNavOrder(orderNav(SCHOOL_NAV, Array.isArray(school.nav_order) ? school.nav_order : null).map(n => n.key))
      setClosures([...cls].sort((a, b) => a.date.localeCompare(b.date)))
      setLoading(false)
    }
    load()
  }, [])

  async function handleSave(e: React.FormEvent) {
    e.preventDefault()
    setSaving(true)
    setSaveError(false)
    try {
      await apiFetch('/school/profile/', {
        method: 'PATCH',
        body: JSON.stringify({
          cancellation_policy_hours: settings.cancellation_policy_hours,
          free_first_lesson: settings.free_first_lesson,
          min_booking_notice_hours: settings.min_booking_notice_hours,
          language: settings.language,
          show_teacher_to_students: settings.show_teacher_to_students,
          show_available_spots_to_students: settings.show_available_spots_to_students,
        }),
      })
      setSaved(true)
      setTimeout(() => setSaved(false), 2500)
    } catch {
      setSaveError(true)
    }
    setSaving(false)
  }

  async function saveDocumentBlock(value: boolean) {
    setSettings(s => ({ ...s, block_booking_on_documents: value }))
    await apiFetch('/school/profile/', {
      method: 'PATCH',
      body: JSON.stringify({ block_booking_on_documents: value }),
    }).catch(() => {})
  }

  function moveNav(index: number, dir: -1 | 1) {
    setNavOrder(order => {
      const j = index + dir
      if (j < 0 || j >= order.length) return order
      const next = [...order]
      const moved = next[index]
      next[index] = next[j]
      next[j] = moved
      return next
    })
  }

  async function saveNavOrder() {
    setNavSaving(true)
    setNavError(false)
    try {
      await apiFetch('/school/profile/', { method: 'PATCH', body: JSON.stringify({ nav_order: navOrder }) })
      // The open layout redraws its sidebar without a reload
      window.dispatchEvent(new CustomEvent(NAV_ORDER_EVENT, { detail: navOrder }))
      setNavSaved(true)
      setTimeout(() => setNavSaved(false), 2500)
    } catch {
      setNavError(true)
    }
    setNavSaving(false)
  }

  // What each package can book is read on the closure's own days (a room
  // course with one Zoom class next week is not "on Zoom" over Christmas), so
  // it is asked again whenever the dates change. The ticks the school has not
  // touched follow the answer.
  async function loadClosureOptions(date: string, end: string) {
    const mine = ++optionsRequest.current
    const query = date ? `?from=${date}&to=${end || date}` : ''
    const options = await apiFetch<ClosureFormOptions>(`/school/closures/form-options/${query}`).catch(() => null)
    if (!options || mine !== optionsRequest.current) return // failed, or the dates moved on: keep what is shown
    const coverage = options.coverage ?? {}
    setClosureOptions({ courses: options.courses ?? [], coverage })
    setNewClosure((c) => (c.extends_packages
      ? { ...c, excluded_packages: proposedExclusions(closurePackages, coverage, c.some_courses_open ? c.open_courses : [], c.excluded_packages, c.touched_packages) }
      : c))
  }

  // "Edit" on a saved closure: the same form, filled with what was saved. Every
  // package tick of a saved closure is the school's own choice: changing the
  // courses here shows what they mean for each package and moves no tick.
  function editClosure(c: Closure) {
    setClosureError(null)
    setClosureNotice(null)
    setEditingClosure(c)
    setNewClosure({
      date: c.date,
      end_date: c.end_date ?? '',
      notes: c.notes ?? '',
      extends_packages: c.extends_packages,
      excluded_packages: c.extends_packages ? [...(c.excluded_packages ?? [])] : [],
      some_courses_open: (c.open_courses ?? []).length > 0,
      open_courses: [...(c.open_courses ?? [])],
      touched_packages: closurePackages.map((p) => p.id),
    })
    loadClosureOptions(c.date, c.end_date ?? '')
    closureFormRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })
  }

  function resetClosureForm() {
    setEditingClosure(null)
    setNewClosure(EMPTY_CLOSURE)
    loadClosureOptions('', '')
  }

  function cancelEditClosure() {
    setClosureError(null)
    resetClosureForm()
  }

  async function saveClosure() {
    if (!newClosure.date) return
    const editing = editingClosure
    const openNow = newClosure.some_courses_open ? newClosure.open_courses : []
    // The list of packages is the school's answer only if the form could show
    // one: when the catalog did not load nothing is sent, and the server's
    // own proposal stands (a new closure) or the saved list does (an edit).
    const listShown = !newClosure.extends_packages || closurePackagesLoaded
    const excludedNow = newClosure.extends_packages ? newClosure.excluded_packages : []

    // An edit sends only what the school changed. A list of packages sent back
    // as it was is still completed by the server (an HQ package flagged out
    // since), and a corrected note must not take days away from anyone.
    const patch: Record<string, unknown> = {}
    if (editing) {
      if (editing.date !== newClosure.date) patch.date = newClosure.date
      if ((editing.end_date ?? null) !== (newClosure.end_date || null)) patch.end_date = newClosure.end_date || null
      if ((editing.notes ?? '') !== newClosure.notes) patch.notes = newClosure.notes
      if (editing.extends_packages !== newClosure.extends_packages) patch.extends_packages = newClosure.extends_packages
      if (newClosure.extends_packages && listShown
          && (!editing.extends_packages || !sameIds(editing.excluded_packages ?? [], excludedNow))) patch.excluded_packages = excludedNow
      if (!sameIds(editing.open_courses ?? [], openNow)) patch.open_courses = openNow
      if (Object.keys(patch).length === 0) {
        cancelEditClosure()
        return
      }
    }
    // Rewriting a closure that already gave its days back recomputes the
    // expiry of every package it touched (students/extensions.py): say so
    // first, as removing it does. The notes and the courses move no package.
    const movesPackages = ['date', 'end_date', 'extends_packages', 'excluded_packages'].some((field) => field in patch)
    if (editing && editing.extended_count > 0 && movesPackages
        && !window.confirm(t('closureEditConfirm', { count: editing.extended_count }))) return

    setAddingClosure(true)
    setClosureError(null)
    setClosureNotice(null)

    // SCH-R3-07: una fine prima dell'inizio veniva riscritta in `null` qui,
    // e la scuola otteneva in silenzio una chiusura di UN giorno al posto di
    // quella che aveva chiesto. Il server sa gia' rifiutarla (R2-M9,
    // SchoolClosureSerializer.validate): si manda quello che e' stato scritto
    // e si mostra la sua risposta, invece di aggiustare i dati di nascosto.
    try {
      const data = editing
        ? await apiFetch<Closure>(`/school/closures/${editing.id}/`, { method: 'PATCH', body: JSON.stringify(patch) })
        : await apiFetch<Closure>('/school/closures/', {
          method: 'POST',
          body: JSON.stringify({
            date: newClosure.date,
            end_date: newClosure.end_date || null,
            type: 'full_day',
            notes: newClosure.notes || '',
            extends_packages: newClosure.extends_packages,
            ...(listShown ? { excluded_packages: excludedNow } : {}),
            open_courses: openNow,
          }),
        })
      // The days a closure gives back are counted in open days, so the other
      // rows' "N packages extended" can move with an edit: read them again
      const fresh = editing && movesPackages ? await apiFetch<Closure[]>('/school/closures/').catch(() => null) : null
      setClosures((c) => (fresh ?? [...c.filter((x) => x.id !== data.id), data]).sort((a, b) => a.date.localeCompare(b.date)))
      if (data.extends_packages) setClosureNotice(data.extended_count)
      resetClosureForm()
    } catch (err) {
      const body = err instanceof ApiError && typeof err.body === 'object' && err.body
        ? (err.body as Record<string, unknown>) : null
      setClosureError(body?.end_date ? t('closureEndBeforeStart') : t('closureSaveFailed'))
    }
    setAddingClosure(false)
  }

  // Names of the packages a closure leaves out, in the reader's language, from
  // the catalog already loaded; a package the school's list cannot show (HQ's)
  // gets a generic label rather than vanishing.
  function excludedNames(c: Closure): string {
    return (c.excluded_packages ?? []).map((id) => {
      const p = closurePackages.find((x) => x.id === id)
      return p ? localizedName(p, uiLocale, '—') : t('closureOtherPackage')
    }).join(', ')
  }

  function courseLabel(course: ClosureCourse): string {
    return course.name || localizedName(course.lesson_type, uiLocale, '—')
  }

  // Names of the courses that go on during a closure. The ones the form no
  // longer lists (deactivated since, an event back in approval) are counted
  // in one label at the end rather than vanishing.
  function openCourseNames(c: Closure): string {
    const ids = c.open_courses ?? []
    const names = closureOptions.courses.filter((course) => ids.includes(course.id)).map(courseLabel)
    const unlisted = ids.length - names.length
    if (unlisted > 0) names.push(t('closureOtherCourses', { count: unlisted }))
    return names.join(', ')
  }

  // The courses that go on in the closure being written, and the packages the
  // form proposes to leave out for them (the school's own ticks are kept)
  const openCourses = newClosure.some_courses_open ? newClosure.open_courses : []
  const unlistedOpen = newClosure.open_courses.filter((id) => !closureOptions.courses.some((course) => course.id === id))
  function withOpenCourses(c: typeof EMPTY_CLOSURE, someOpen: boolean, courses: string[]): typeof EMPTY_CLOSURE {
    return {
      ...c,
      some_courses_open: someOpen,
      open_courses: courses,
      excluded_packages: c.extends_packages
        ? proposedExclusions(closurePackages, closureOptions.coverage, someOpen ? courses : [], c.excluded_packages, c.touched_packages)
        : [],
    }
  }

  async function deleteClosure(closure: Closure) {
    // Removing a closure that gave days back takes them back from every
    // package (students/extensions.py): say so first. The row goes only
    // once the server has agreed — a refused delete used to vanish from the
    // list while the closure stayed.
    if (closure.extends_packages && closure.extended_count > 0
        && !window.confirm(t('closureDeleteConfirm', { count: closure.extended_count }))) return
    setClosureError(null)
    try {
      await apiFetch(`/school/closures/${closure.id}/`, { method: 'DELETE' })
      setClosures((c) => c.filter((x) => x.id !== closure.id))
      if (editingClosure?.id === closure.id) cancelEditClosure()
    } catch {
      setClosureError(t('closureDeleteFailed'))
    }
  }

  if (loading) return <div className="text-sm text-gray-400">{t('loading')}</div>

  return (
    <div className="max-w-2xl space-y-8">
      <div>
        <h1 className="text-2xl font-bold text-gray-900">{t('title')}</h1>
        <p className="text-gray-500 text-sm mt-1">{t('subtitle')}</p>
      </div>

      {/* Operational Settings */}
      <form onSubmit={handleSave} className="bg-white rounded-xl border border-gray-100 p-6 space-y-5">
        <h2 className="font-semibold text-gray-900">{t('operationalRules')}</h2>

        {saved && (
          <div className="p-3 bg-green-50 text-green-700 rounded-lg text-sm">{t('settingsSaved')}</div>
        )}
        {saveError && (
          <div className="p-3 bg-red-50 text-red-700 rounded-lg text-sm">{t('settingsSaveFailed')}</div>
        )}

        {/* One column, on every screen (Carlo, 2026-09-22): side by side the
            two-hour fields and the toggles got clipped on a phone. */}
        <div className="grid grid-cols-1 gap-4">
          <div>
            <label className="block text-sm font-medium text-gray-700 mb-1">
              {t('cancellationPolicy')}
            </label>
            <input
              type="number"
              min={0}
              value={settings.cancellation_policy_hours}
              onChange={(e) => setSettings((s) => ({ ...s, cancellation_policy_hours: Number(e.target.value) }))}
              className="w-24 px-3 py-2 rounded-lg border border-gray-200 text-sm focus:outline-none focus:ring-2 focus:ring-[#6B1F3A]/20"
            />
            <p className="text-xs text-gray-400 mt-1">{t('cancellationPolicyHelp')}</p>
          </div>

          <div>
            <label className="block text-sm font-medium text-gray-700 mb-1">
              {t('minBookingNotice')}
            </label>
            <input
              type="number"
              min={0}
              value={settings.min_booking_notice_hours}
              onChange={(e) => setSettings((s) => ({ ...s, min_booking_notice_hours: Number(e.target.value) }))}
              className="w-24 px-3 py-2 rounded-lg border border-gray-200 text-sm focus:outline-none focus:ring-2 focus:ring-[#6B1F3A]/20"
            />
            <p className="text-xs text-gray-400 mt-1">{t('minBookingNoticeHelp')}</p>
          </div>

          <div className="flex flex-col justify-center">
            <label className="flex items-center gap-3 cursor-pointer">
              <div className="relative shrink-0">
                <input
                  type="checkbox"
                  className="sr-only"
                  checked={settings.free_first_lesson}
                  onChange={(e) => setSettings((s) => ({ ...s, free_first_lesson: e.target.checked }))}
                />
                <div className={`w-10 h-6 rounded-full transition ${settings.free_first_lesson ? 'bg-[#6B1F3A]' : 'bg-gray-200'}`} />
                <div className={`absolute top-1 w-4 h-4 bg-white rounded-full shadow transition-all ${settings.free_first_lesson ? 'left-5' : 'left-1'}`} />
              </div>
              <div>
                <p className="text-sm font-medium text-gray-700">{t('freeFirstLesson')}</p>
                <p className="text-xs text-gray-400">{t('freeFirstLessonDesc')}</p>
              </div>
            </label>
          </div>

          {/* Mostra/nascondi insegnante alle allieve */}
          <div className="flex flex-col justify-center">
            <label className="flex items-center gap-3 cursor-pointer">
              <div className="relative shrink-0">
                <input
                  type="checkbox"
                  className="sr-only"
                  checked={settings.show_teacher_to_students}
                  onChange={(e) => setSettings((s) => ({ ...s, show_teacher_to_students: e.target.checked }))}
                />
                <div className={`w-10 h-6 rounded-full transition ${settings.show_teacher_to_students ? 'bg-[#6B1F3A]' : 'bg-gray-200'}`} />
                <div className={`absolute top-1 w-4 h-4 bg-white rounded-full shadow transition-all ${settings.show_teacher_to_students ? 'left-5' : 'left-1'}`} />
              </div>
              <div>
                <p className="text-sm font-medium text-gray-700">{t('showTeacher')}</p>
                <p className="text-xs text-gray-400">{t('showTeacherDesc')}</p>
              </div>
            </label>
          </div>

          {/* Mostra/nascondi "N posti disponibili" alle allieve (prenotazione + bacheca pubblica) */}
          <div className="flex flex-col justify-center">
            <label className="flex items-center gap-3 cursor-pointer">
              <div className="relative shrink-0">
                <input
                  type="checkbox"
                  className="sr-only"
                  checked={settings.show_available_spots_to_students}
                  onChange={(e) => setSettings((s) => ({ ...s, show_available_spots_to_students: e.target.checked }))}
                />
                <div className={`w-10 h-6 rounded-full transition ${settings.show_available_spots_to_students ? 'bg-[#6B1F3A]' : 'bg-gray-200'}`} />
                <div className={`absolute top-1 w-4 h-4 bg-white rounded-full shadow transition-all ${settings.show_available_spots_to_students ? 'left-5' : 'left-1'}`} />
              </div>
              <div>
                <p className="text-sm font-medium text-gray-700">{t('showSpots')}</p>
                <p className="text-xs text-gray-400">{t('showSpotsDesc')}</p>
              </div>
            </label>
          </div>

          <div>
            <label className="block text-sm font-medium text-gray-700 mb-1">
              {t('schoolLanguage')}
            </label>
            <select
              value={settings.language}
              onChange={(e) => setSettings((s) => ({ ...s, language: e.target.value }))}
              className="w-48 px-3 py-2 rounded-lg border border-gray-200 text-sm bg-white focus:outline-none focus:ring-2 focus:ring-[#6B1F3A]/20"
            >
              {LANGUAGES.map((l) => (
                <option key={l.value} value={l.value}>{l.label}</option>
              ))}
            </select>
            <p className="text-xs text-gray-400 mt-1">{t('schoolLanguageHelp')}</p>
          </div>
        </div>

        <div className="pt-2">
          <button
            type="submit"
            disabled={saving}
            className="px-5 py-2.5 bg-[#6B1F3A] text-white rounded-lg text-sm font-medium hover:bg-[#5a1930] transition disabled:opacity-50"
          >
            {saving ? t('saving') : t('saveSettings')}
          </button>
        </div>
      </form>

      {/* Documenti richiesti alle allieve */}
      <div className="bg-white rounded-xl border border-gray-100 p-6 space-y-4">
        <div>
          <h2 className="font-semibold text-gray-900">{t('documentsTitle')}</h2>
          <p className="text-sm text-gray-500 mt-1">{t('documentsDesc')}</p>
        </div>

        <label className="flex items-start gap-3 p-3 rounded-xl border border-gray-100 bg-gray-50">
          <input
            type="checkbox"
            checked={settings.block_booking_on_documents}
            onChange={(e) => saveDocumentBlock(e.target.checked)}
            className="mt-0.5 accent-[#6B1F3A]"
          />
          <span>
            <span className="block text-sm font-medium text-gray-800">{t('blockBooking')}</span>
            <span className="block text-xs text-gray-500 mt-0.5">{t('blockBookingHelp')}</span>
          </span>
        </label>

        <DocumentTypesManager />
      </div>

      {/* Closure Days */}
      <div className="bg-white rounded-xl border border-gray-100 p-6 space-y-4">
        <h2 className="font-semibold text-gray-900">{t('closureDays')}</h2>
        <p className="text-sm text-gray-500">{t('closureDaysDesc')}</p>

        {/* Add form; "Edit" on a saved closure fills it and it saves that one */}
        <div
          ref={closureFormRef}
          className={`space-y-3 p-4 bg-gray-50 rounded-xl border ${editingClosure ? 'border-[#6B1F3A]/40' : 'border-gray-100'}`}
        >
          {editingClosure && (
            <p className="text-sm font-medium text-[#6B1F3A]">
              {t('closureEditing', { dates: closureSpan(editingClosure, uiLocale) })}
            </p>
          )}
          <div className="grid grid-cols-2 gap-3">
            <div>
              <label className="block text-xs font-medium text-gray-600 mb-1">{t('from')}</label>
              <input
                type="date"
                value={newClosure.date}
                onChange={(e) => {
                  setNewClosure((c) => ({ ...c, date: e.target.value }))
                  loadClosureOptions(e.target.value, newClosure.end_date)
                }}
                className="w-full px-3 py-2 rounded-lg border border-gray-200 text-sm focus:outline-none focus:ring-2 focus:ring-[#6B1F3A]/20 bg-white"
              />
            </div>
            <div>
              <label className="block text-xs font-medium text-gray-600 mb-1">{t('to')}</label>
              <input
                type="date"
                value={newClosure.end_date}
                min={newClosure.date || undefined}
                onChange={(e) => {
                  setNewClosure((c) => ({ ...c, end_date: e.target.value }))
                  loadClosureOptions(newClosure.date, e.target.value)
                }}
                className="w-full px-3 py-2 rounded-lg border border-gray-200 text-sm focus:outline-none focus:ring-2 focus:ring-[#6B1F3A]/20 bg-white"
              />
            </div>
          </div>
          <label className="flex items-start gap-2 text-sm text-gray-700 cursor-pointer">
            <input
              type="checkbox"
              checked={newClosure.some_courses_open}
              onChange={(e) => setNewClosure((c) => withOpenCourses(c, e.target.checked, c.open_courses))}
              className="mt-0.5 rounded border-gray-300 text-[#6B1F3A] focus:ring-[#6B1F3A]/20"
            />
            <span>
              {t('closureOpenCourses')}
              <span className="block text-xs text-gray-400 mt-0.5">{t('closureOpenCoursesHelp')}</span>
            </span>
          </label>
          {newClosure.some_courses_open && (
            <div className="ml-6 rounded-lg border border-gray-100 bg-gray-50 px-3 py-2.5">
              <p className="text-xs font-medium text-gray-700 mb-2">{t('closureCoursesTitle')}</p>
              {closureOptions.courses.length === 0 && unlistedOpen.length === 0 ? (
                <p className="text-xs text-gray-400">{t('closureNoCourses')}</p>
              ) : (
                <div className="flex flex-wrap gap-x-4 gap-y-1.5">
                  {closureOptions.courses.map((course) => (
                    <label key={course.id} className="flex items-center gap-1.5 text-sm text-gray-700 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={newClosure.open_courses.includes(course.id)}
                        onChange={(e) => setNewClosure((c) => withOpenCourses(c, true, e.target.checked
                          ? [...c.open_courses, course.id]
                          : c.open_courses.filter((id) => id !== course.id)))}
                        className="rounded border-gray-300 text-[#6B1F3A] focus:ring-[#6B1F3A]/20"
                      />
                      <span>
                        {courseLabel(course)}
                        {course.is_online && <span className="text-xs text-gray-400"> ({t('closureCourseOnline')})</span>}
                        {course.is_special_event && <span className="text-xs text-gray-400"> ({t('closureCourseEvent')})</span>}
                      </span>
                    </label>
                  ))}
                  {/* Named by the saved closure and no longer listed (deactivated,
                      an event back in approval): they can only be taken off */}
                  {unlistedOpen.length > 0 && (
                    <label className="flex items-center gap-1.5 text-sm text-gray-500 cursor-pointer">
                      <input
                        type="checkbox"
                        checked
                        onChange={() => setNewClosure((c) => withOpenCourses(c, true, c.open_courses.filter((id) => !unlistedOpen.includes(id))))}
                        className="rounded border-gray-300 text-[#6B1F3A] focus:ring-[#6B1F3A]/20"
                      />
                      <span>{t('closureOtherCourses', { count: unlistedOpen.length })}</span>
                    </label>
                  )}
                </div>
              )}
            </div>
          )}
          <label className="flex items-start gap-2 text-sm text-gray-700 cursor-pointer">
            <input
              type="checkbox"
              checked={newClosure.extends_packages}
              onChange={(e) => setNewClosure((c) => ({
                ...c,
                extends_packages: e.target.checked,
                // Proposal from the package flag and from the courses that go
                // on; the school decides below, closure by closure
                touched_packages: [],
                excluded_packages: e.target.checked
                  ? proposedExclusions(closurePackages, closureOptions.coverage, c.some_courses_open ? c.open_courses : [], [], [])
                  : [],
              }))}
              className="mt-0.5 rounded border-gray-300 text-[#6B1F3A] focus:ring-[#6B1F3A]/20"
            />
            <span>
              {t('closureExtends')}
              <span className="block text-xs text-gray-400 mt-0.5">{t('closureExtendsHelp')}</span>
            </span>
          </label>
          {newClosure.extends_packages && (
            <div className="ml-6 rounded-lg border border-gray-100 bg-gray-50 px-3 py-2.5">
              <p className="text-xs font-medium text-gray-700">{t('closurePackagesTitle')}</p>
              <p className="text-xs text-gray-400 mt-0.5 mb-2">{t('closurePackagesHelp')}</p>
              {!closurePackagesLoaded ? (
                <p className="text-xs text-amber-700">{t('closurePackagesUnavailable')}</p>
              ) : closurePackages.length === 0 ? (
                <p className="text-xs text-gray-400">{t('closureNoPackages')}</p>
              ) : (
                <div className="space-y-1.5">
                  {closurePackages.map((p) => {
                    const on = !newClosure.excluded_packages.includes(p.id)
                    const fate = packageFate(closureOptions.coverage[p.id], openCourses)
                    // No days back and no lesson to book: the one combination
                    // that leaves a student with nothing
                    const stranded = !on && fate === 'stops'
                    return (
                      <label key={p.id} className="flex items-start gap-1.5 text-sm text-gray-700 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={on}
                          onChange={(e) => setNewClosure((c) => ({
                            ...c,
                            touched_packages: c.touched_packages.includes(p.id) ? c.touched_packages : [...c.touched_packages, p.id],
                            excluded_packages: e.target.checked
                              ? c.excluded_packages.filter((id) => id !== p.id)
                              : [...c.excluded_packages, p.id],
                          }))}
                          className="mt-0.5 rounded border-gray-300 text-[#6B1F3A] focus:ring-[#6B1F3A]/20"
                        />
                        <span>
                          <span className={on ? '' : 'text-gray-400 line-through'}>
                            {localizedName(p, uiLocale, '—')}
                            {!p.active && <span className="text-xs text-gray-400"> ({t('closureInactiveTag')})</span>}
                          </span>
                          {stranded && <span className="block text-xs text-amber-700">{t('closurePackageStranded')}</span>}
                          {!stranded && fate === 'continues' && <span className="block text-xs text-gray-400">{t('closurePackageContinues')}</span>}
                          {fate === 'mixed' && <span className="block text-xs text-gray-400">{t('closurePackageMixed')}</span>}
                        </span>
                      </label>
                    )
                  })}
                </div>
              )}
            </div>
          )}
          <div className="flex gap-2">
            <input
              type="text"
              placeholder={t('notePlaceholder')}
              value={newClosure.notes}
              onChange={(e) => setNewClosure((c) => ({ ...c, notes: e.target.value }))}
              className="flex-1 px-3 py-2 rounded-lg border border-gray-200 text-sm focus:outline-none focus:ring-2 focus:ring-[#6B1F3A]/20 bg-white"
            />
            {editingClosure && (
              <button
                onClick={cancelEditClosure}
                disabled={addingClosure}
                className="px-4 py-2 border border-gray-200 bg-white text-gray-700 rounded-lg text-sm font-medium disabled:opacity-50 whitespace-nowrap"
              >
                {t('closureCancelEdit')}
              </button>
            )}
            <button
              onClick={saveClosure}
              disabled={addingClosure || !newClosure.date}
              className="px-4 py-2 bg-gray-900 text-white rounded-lg text-sm font-medium disabled:opacity-50 whitespace-nowrap"
            >
              {editingClosure
                ? (addingClosure ? t('saving') : t('closureSaveChanges'))
                : (addingClosure ? t('adding') : t('addBtn'))}
            </button>
          </div>
          {closureError && (
            <p className="mt-2 text-sm text-red-600">{closureError}</p>
          )}
          {closureNotice !== null && (
            <p className="mt-2 text-sm text-green-700">{t('closureExtendedCount', { count: closureNotice })}</p>
          )}
        </div>

        {/* List */}
        {closures.length > 0 ? (
          <div className="space-y-2">
            {closures.map((c) => {
              const editingThis = editingClosure?.id === c.id
              return (
                <div
                  key={c.id}
                  className={`flex items-center justify-between bg-amber-50 border rounded-lg px-4 py-3 ${editingThis ? 'border-[#6B1F3A]/40' : 'border-amber-100'}`}
                >
                  <div className="flex items-center gap-3">
                    <div className="w-2 h-2 rounded-full bg-amber-400 shrink-0" />
                    <div>
                      <span className="text-sm font-medium text-gray-800">{closureSpan(c, uiLocale)}</span>
                      {c.notes && (
                        <span className="block text-xs text-amber-700 mt-0.5">{c.notes}</span>
                      )}
                      {(c.open_courses ?? []).length > 0 && (
                        <span className="block text-xs text-gray-600 mt-0.5">{t('closureOpenPill', { names: openCourseNames(c) })}</span>
                      )}
                      {c.extends_packages && (
                        <span className="block text-xs text-[#6B1F3A] mt-0.5">
                          {t('closureExtendsPill')} · {t('closureDaysGiven', { count: closureDays(c) })} · {t('closureExtendedCount', { count: c.extended_count })}
                          {(c.excluded_packages ?? []).length > 0 && (
                            <span className="text-gray-400"> · {t('closureExcept', { names: excludedNames(c) })}</span>
                          )}
                        </span>
                      )}
                    </div>
                  </div>
                  <div className="flex items-center gap-3 ml-4 shrink-0">
                    {/* A partial closure (Django admin) has an hour this form does not show */}
                    {(c.type ?? 'full_day') === 'full_day' && (
                      <button onClick={() => editClosure(c)} disabled={editingThis || addingClosure} className="text-xs text-gray-500 hover:text-gray-800 disabled:opacity-40">
                        {t('closureEdit')}
                      </button>
                    )}
                    <button onClick={() => deleteClosure(c)} disabled={addingClosure} className="text-xs text-red-400 hover:text-red-600 disabled:opacity-40">
                      {t('remove')}
                    </button>
                  </div>
                </div>
              )
            })}
          </div>
        ) : (
          <p className="text-sm text-gray-400">{t('noClosureDays')}</p>
        )}
      </div>
      {/* Menu order: the sidebar follows it for the whole school */}
      <div className="bg-white rounded-xl border border-gray-100 p-6 space-y-4">
        <div>
          <h2 className="font-semibold text-gray-900">{t('navOrderTitle')}</h2>
          <p className="text-xs text-gray-400 mt-1">{t('navOrderHelp')}</p>
        </div>
        <ul className="divide-y divide-gray-50 border border-gray-100 rounded-lg">
          {navOrder.map((key, i) => (
            <li key={key} className="flex items-center justify-between px-3 py-2 text-sm text-gray-700">
              <span>{tNav(key as Parameters<typeof tNav>[0])}</span>
              <span className="flex gap-1">
                <button type="button" onClick={() => moveNav(i, -1)} disabled={i === 0} aria-label={t('moveUp')} title={t('moveUp')}
                  className="px-2 py-0.5 rounded border border-gray-200 text-xs text-gray-500 hover:bg-gray-50 disabled:opacity-30">▲</button>
                <button type="button" onClick={() => moveNav(i, 1)} disabled={i === navOrder.length - 1} aria-label={t('moveDown')} title={t('moveDown')}
                  className="px-2 py-0.5 rounded border border-gray-200 text-xs text-gray-500 hover:bg-gray-50 disabled:opacity-30">▼</button>
              </span>
            </li>
          ))}
        </ul>
        <div className="flex items-center gap-3">
          <button type="button" onClick={saveNavOrder} disabled={navSaving}
            className="px-4 py-2 bg-[#6B1F3A] text-white rounded-lg text-sm font-medium hover:opacity-90 transition disabled:opacity-40">
            {t('navOrderSave')}
          </button>
          {navSaved && <span className="text-sm text-green-600">{t('navOrderSaved')}</span>}
          {navError && <span className="text-sm text-red-600">{t('settingsSaveFailed')}</span>}
        </div>
      </div>
    </div>
  )
}
