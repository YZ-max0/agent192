import { fetch } from "@/core/api/fetcher";
import { getBackendBaseURL } from "@/core/config";

export type Sag2Library = {
  name: string;
  files: number;
};

export type Sag2Libraries = {
  corpus?: string;
  libraries: Sag2Library[];
  library_count?: number;
  total_files?: number;
  default_library?: string;
  error?: string;
};

/**
 * SAG 语料库下的知识库列表。
 *
 * 数据源是后端读 extensions_config 里 sag2 MCP server 的 SAG2_CORPUS，
 * 与 MCP server 本身同源，不会出现"界面显示 A、实际检索 B"的漂移。
 */
export async function listSag2Libraries(): Promise<Sag2Libraries> {
  const res = await fetch(`${getBackendBaseURL()}/api/sag2/libraries`, {
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error(`Failed to load SAG2 libraries: ${res.statusText}`);
  }
  return (await res.json()) as Sag2Libraries;
}
