"use client";

import Image, { type ImageProps } from "next/image";
import { useState } from "react";

/**
 * A publisher's picture that removes itself when it fails to load. Pictures
 * come from hundreds of other sites, and some refuse or break (cbc.ca's
 * HTTP/2 errors, sites that block cross-origin use): a page then reads as
 * text, not as a grey frame where a photo should be. The server pages that
 * show one picture use this; the cards keep the same rule in their own state.
 */
export function PublisherImage(props: ImageProps) {
  const [failed, setFailed] = useState(false);
  if (failed) return null;
  return <Image {...props} alt={props.alt} onError={() => setFailed(true)} />;
}
