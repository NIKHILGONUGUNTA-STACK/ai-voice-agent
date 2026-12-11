import en from "./en/ui.json";
import hi from "./hi/ui.json";

export type UiCatalog = typeof en;

export function getUiCatalog(language: string): UiCatalog {
  return language === "hi" ? hi : en;
}
