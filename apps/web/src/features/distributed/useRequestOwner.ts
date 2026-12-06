import { useEffect, useRef } from 'react';

export function useRequestOwner() {
  const request = useRef<AbortController | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    request.current = controller;
    return () => controller.abort();
  }, []);
  return request;
}
