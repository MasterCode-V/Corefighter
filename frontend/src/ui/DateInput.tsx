import { CalendarIcon } from './Icons'

type DateInputProps = {
  value: string
  onChange: (value: string) => void
  className?: string
}

/** Normalized date field — same Chrome-style look on iOS Safari and Android. */
export function DateInput({ value, onChange, className }: DateInputProps) {
  const empty = !value

  return (
    <span className={`cf-date-wrap${className ? ` ${className}` : ''}`}>
      <input
        type="date"
        className={`cf-input cf-input--date${empty ? ' cf-input--date-empty' : ''}`}
        value={value}
        lang="en-US"
        onChange={(e) => onChange(e.target.value)}
      />
      {empty && (
        <span className="cf-date-wrap__placeholder" aria-hidden="true">
          mm/dd/yyyy
        </span>
      )}
      <span className="cf-date-wrap__icon" aria-hidden="true">
        <CalendarIcon size={16} />
      </span>
    </span>
  )
}
