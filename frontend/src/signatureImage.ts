export const MAX_SIGNATURE_IMAGE_BYTES = 2 * 1024 * 1024

export interface SignatureImageCandidate {
  type: string
  size: number
}

export function signatureImageError(file: SignatureImageCandidate): string | null {
  if (file.type !== 'image/png') return 'Bitte ein PNG auswählen.'
  if (file.size > MAX_SIGNATURE_IMAGE_BYTES) {
    return 'Das Unterschrift-Bild darf höchstens 2 MB groß sein.'
  }
  return null
}
