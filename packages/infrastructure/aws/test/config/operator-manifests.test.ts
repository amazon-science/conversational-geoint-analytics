/**
 * Tests for the operator manifest loader.
 *
 * Pins the parser against fixture manifests so a format change or parse
 * regression can't silently mis-create ECR repos (the mirror scripts and CDK
 * both consume the same files).
 */

import * as fs from "fs";
import * as os from "os";
import * as path from "path";
import {
  operatorChartRepos,
  operatorImageRepos,
} from "../../lib/config/operator-manifests";

describe("operator-manifests", () => {
  describe("against the real manifests", () => {
    it("parses chart names from operator-charts.manifest", () => {
      const charts = operatorChartRepos();
      expect(charts.length).toBeGreaterThan(0);
      // Sentinel entries that mirror-charts.sh has always pushed
      expect(charts).toContain("cert-manager");
      expect(charts).toContain("external-secrets");
      // Names only — no fields, no ${VAR} references
      for (const chart of charts) {
        expect(chart).not.toContain("|");
        expect(chart).not.toContain("${");
      }
    });

    it("parses ECR repo paths from operator-images.manifest", () => {
      const repos = operatorImageRepos();
      expect(repos.length).toBeGreaterThan(0);
      for (const repo of repos) {
        expect(repo).not.toContain("|");
        // Repo creation is tag-agnostic — version vars stay in the tag field
        expect(repo).not.toContain("${");
      }
    });
  });

  describe("parsing behavior (fixture manifests)", () => {
    let tmpDir: string;
    let prevCwd: string;

    const writeManifest = (name: string, content: string) => {
      fs.mkdirSync(path.join(tmpDir, "packages", "infrastructure"), {
        recursive: true,
      });
      fs.writeFileSync(
        path.join(tmpDir, "packages", "infrastructure", name),
        content
      );
    };

    beforeEach(() => {
      prevCwd = process.cwd();
      tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), "manifest-test-"));
      process.chdir(tmpDir);
    });

    afterEach(() => {
      process.chdir(prevCwd);
      fs.rmSync(tmpDir, { recursive: true, force: true });
    });

    it("skips comments and blank lines, extracts the right field", () => {
      writeManifest(
        "operator-charts.manifest",
        [
          "# header comment",
          "",
          "chart-a|oci|oci://example/chart-a|1.0.0",
          "  # indented comment",
          "chart-b|https|https://example.dev|${SOME_VERSION}",
          "   ",
        ].join("\n")
      );
      expect(operatorChartRepos()).toEqual(["chart-a", "chart-b"]);
    });

    it("extracts ecr_repo (field 4) and leaves ${VAR} tags unresolved", () => {
      writeManifest(
        "operator-images.manifest",
        [
          "img-a|docker.io/library/img-a|${IMG_A_VERSION}|library/img-a",
          "img-b|ghcr.io/org/img-b|v2|org/img-b",
        ].join("\n")
      );
      expect(operatorImageRepos()).toEqual(["library/img-a", "org/img-b"]);
    });

    it("throws on a line with too few fields", () => {
      writeManifest("operator-images.manifest", "img-a|docker.io/img-a");
      expect(() => operatorImageRepos()).toThrow(/Malformed line 1/);
    });

    it("throws on a line with an empty required field", () => {
      writeManifest(
        "operator-images.manifest",
        "img-a|docker.io/img-a|v1|"
      );
      expect(() => operatorImageRepos()).toThrow(/Malformed line 1/);
    });

    it("throws a clear error when the manifest cannot be located", () => {
      expect(() => operatorChartRepos()).toThrow(
        /Could not locate operator-charts.manifest/
      );
    });
  });
});
