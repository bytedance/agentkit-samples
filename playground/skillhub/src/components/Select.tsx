/*
 * Copyright (c) 2026 ByteDance Ltd. and/or its affiliates
 * SPDX-License-Identifier: MIT
 */
import {
  Children,
  isValidElement,
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from 'react';
import { Check, ChevronDown } from 'lucide-react';

export interface SelectChangeEvent {
  detail: { value: string };
}

interface SelectItemProps {
  value: string;
  children?: ReactNode;
  disabled?: boolean;
}

export function SelectItem(_props: SelectItemProps): null {
  return null;
}

interface SelectProps {
  value?: string;
  placeholder?: string;
  onChange?: (event: SelectChangeEvent) => void;
  size?: 'small' | 'medium' | 'large';
  disabled?: boolean;
  'aria-label'?: string;
  children?: ReactNode;
  className?: string;
}

interface Option {
  value: string;
  label: string;
  disabled: boolean;
}

function collectOptions(children: ReactNode): Option[] {
  const options: Option[] = [];
  Children.forEach(children, (child) => {
    if (!isValidElement<SelectItemProps>(child)) return;
    const props = child.props;
    options.push({
      value: String(props.value ?? ''),
      label:
        typeof props.children === 'string' || typeof props.children === 'number'
          ? String(props.children)
          : String(props.value ?? ''),
      disabled: Boolean(props.disabled),
    });
  });
  return options;
}

/**
 * Local, dependency-free Select/SelectItem implementation.
 */
export function Select({
  value,
  placeholder,
  onChange,
  size = 'medium',
  disabled = false,
  'aria-label': ariaLabel,
  children,
  className = '',
}: SelectProps) {
  const options = collectOptions(children);
  const selectedIndex = options.findIndex((option) => option.value === value);
  const firstEnabledIndex = options.findIndex((option) => !option.disabled);
  const selected = selectedIndex >= 0 ? options[selectedIndex] : null;
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(selectedIndex);
  const rootRef = useRef<HTMLDivElement>(null);
  const listboxId = useId();
  const label = ariaLabel || placeholder || '选择选项';

  useEffect(() => {
    setActiveIndex(selectedIndex >= 0 ? selectedIndex : firstEnabledIndex);
  }, [selectedIndex, firstEnabledIndex, open]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) setOpen(false);
    };
    const onKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key === 'Escape') setOpen(false);
    };
    document.addEventListener('mousedown', onPointerDown);
    document.addEventListener('keydown', onKeyDown);
    return () => {
      document.removeEventListener('mousedown', onPointerDown);
      document.removeEventListener('keydown', onKeyDown);
    };
  }, [open]);

  useEffect(() => {
    if (disabled) setOpen(false);
  }, [disabled]);

  function moveActive(step: number) {
    if (!options.length) return;
    let index = activeIndex;
    for (let i = 0; i < options.length; i += 1) {
      index = (index + step + options.length) % options.length;
      if (!options[index].disabled) break;
    }
    setActiveIndex(index);
  }

  function choose(option: Option) {
    if (option.disabled) return;
    onChange?.({ detail: { value: option.value } });
    setOpen(false);
  }

  function handleTriggerKeyDown(event: KeyboardEvent<HTMLButtonElement>) {
    if (disabled) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (!open) {
        setOpen(true);
        const start = selectedIndex >= 0 ? selectedIndex : event.key === 'ArrowDown' ? -1 : 0;
        setActiveIndex(start);
        if (event.key === 'ArrowDown') {
          const first = options.findIndex((option) => !option.disabled);
          if (selectedIndex < 0 && first >= 0) setActiveIndex(first);
        }
      } else {
        moveActive(event.key === 'ArrowDown' ? 1 : -1);
      }
      return;
    }
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      if (!open) {
        setOpen(true);
      } else if (options[activeIndex] && !options[activeIndex].disabled) {
        choose(options[activeIndex]);
      }
      return;
    }
    if (event.key === 'Home' && open) {
      event.preventDefault();
      const first = options.findIndex((option) => !option.disabled);
      if (first >= 0) setActiveIndex(first);
    }
    if (event.key === 'End' && open) {
      event.preventDefault();
      for (let i = options.length - 1; i >= 0; i -= 1) {
        if (!options[i].disabled) {
          setActiveIndex(i);
          break;
        }
      }
    }
  }

  return (
    <div
      ref={rootRef}
      className={`skill-select ${size === 'large' ? 'large' : ''} ${open ? 'open' : ''} ${className}`.trim()}
    >
      <button
        type="button"
        className="skill-select-trigger"
        role="combobox"
        aria-label={label}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={listboxId}
        aria-activedescendant={open && activeIndex >= 0 ? `${listboxId}-${activeIndex}` : undefined}
        disabled={disabled}
        onClick={() => !disabled && setOpen((next) => !next)}
        onKeyDown={handleTriggerKeyDown}
      >
        <span className={selected ? 'skill-select-value' : 'skill-select-placeholder'}>
          {selected ? selected.label : value || placeholder || '请选择'}
        </span>
        <ChevronDown size={14} aria-hidden="true" />
      </button>
      {open ? (
        <div className="skill-select-menu" id={listboxId} role="listbox" aria-label={label}>
          {options.map((option, index) => {
            const isSelected = option.value === value;
            const isActive = index === activeIndex;
            return (
              <button
                key={option.value}
                id={`${listboxId}-${index}`}
                type="button"
                role="option"
                aria-selected={isSelected}
                disabled={option.disabled}
                tabIndex={-1}
                className={`skill-select-option ${isActive ? 'active' : ''} ${isSelected ? 'selected' : ''}`.trim()}
                onMouseEnter={() => !option.disabled && setActiveIndex(index)}
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => choose(option)}
              >
                <span>{option.label}</span>
                {isSelected ? <Check size={13} aria-hidden="true" /> : null}
              </button>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}
