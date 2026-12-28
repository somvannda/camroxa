"use client";

import { useEffect, useState } from "react";
import { CatalogError } from "@/lib/catalog-api";

export type CatalogState<T> = {
  data: T | null;
  loading: boolean;
  error: string;
  status: number;
};

/** Load once per `key`; a late answer for an earlier key is ignored. */
export function useCatalog<T>(key: string, load: () => Promise<T>): CatalogState<T> {
  const [state, setState] = useState<CatalogState<T>>({
    data: null,
    loading: true,
    error: "",
    status: 0,
  });

  useEffect(() => {
    let active = true;
    setState({ data: null, loading: true, error: "", status: 0 });
    load().then(
      (data) => active && setState({ data, loading: false, error: "", status: 200 }),
      (cause) =>
        active &&
        setState({
          data: null,
          loading: false,
          error: cause instanceof Error ? cause.message : "Could not load music.",
          status: cause instanceof CatalogError ? cause.status : 0,
        })
    );
    return () => {
      active = false;
    };
    // `key` names the request; `load` is a new closure on every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key]);

  return state;
}
