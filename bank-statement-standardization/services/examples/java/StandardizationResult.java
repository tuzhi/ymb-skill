import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.core.JsonGenerator;

import java.io.IOException;
import java.io.InputStream;
import java.nio.file.Path;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.nio.file.AtomicMoveNotSupportedException;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.zip.ZipEntry;
import java.util.zip.ZipFile;
import java.util.zip.ZipOutputStream;

/**
 * Python StandardizationResult 的 Java 对接 DTO（Java 17，依赖 jackson-databind 2.x）。
 * 字段、方法保留 Python 的 snake_case 命名，便于逐项对照；无需 Lombok。
 * Python 原有 Mapping 字段保留为 Map，六张业务表使用强类型 DTO。
 * 用法：StandardizationResult.read_zip(Path.of("result.zip"))；
 *       StandardizationResult.read_dataset(Path.of("dataset.zip"))。
 * 按 ZIP 成员流读取、不解压落盘，但最终 DTO 全量驻留内存，并非逐行消费接口。
 */
public class StandardizationResult {
    public enum RunStatus { RUNNING, DONE, ERROR, BLOCKED }

    public String run_id;
    public RunStatus status;
    public String next_action;
    public String message;
    public Map<String, Object> client;
    public Map<String, Object> rule_snapshot;
    public Map<String, Object> summary;
    public List<FileResultDTO> file_results;
    public Map<String, Object> stages;
    public Map<String, Object> qc_client;
    public Map<String, Object> business_summary;
    public StandardizationDataset dataset;
    public Map<String, Object> deliverable;
    // 以下默认值与 Python dataclass 一致，兼容省略可选字段的旧示例。
    public Map<String, Object> action = Map.of();
    public String parent_run_id = "";
    public String reason_code = "";
    public List<String> artifact_refs = List.of();
    public String context_ref = "";
    public int contract_version = 1;
    public String error;

    /** 单个输入文件的结果，与 Python FileResultDTO 及 JSON 字段一一对应。 */
    public static class FileResultDTO {
        public String file_id; // 输入文件内容标识。
        public String file_name; // 原始文件名。
        public String status; // PENDING / DONE / BLOCKED / ERROR。
        public String message = ""; // 中文摘要，兼容旧报文缺失。
        public String reason_code = ""; // 机器可读原因码。
        public int record_count = 0; // 解析交易笔数。
        public String owner_name; // 本方名称，缺失或不唯一为 null。
        public String owner_account; // 字符串账号，保留前导零和掩码。
        public Map<String, Object> route = Map.of(); // 模板、Reader、银行、账户类型。
        public Map<String, Object> qc_file = Map.of(); // QC 状态、计数及完整规则明细。
    }

    private static final ObjectMapper MAPPER = new ObjectMapper()
            .disable(DeserializationFeature.FAIL_ON_UNKNOWN_PROPERTIES)
            .enable(DeserializationFeature.USE_BIG_DECIMAL_FOR_FLOATS)
            .enable(DeserializationFeature.FAIL_ON_TRAILING_TOKENS);

    /** 读取 Python write_zip 生成的完整结果。 */
    public static StandardizationResult read_zip(Path path) throws IOException {
        return read_zip(path, "standardization_result.json");
    }

    /** 对应 Python 自定义 member_name；缺失、重复成员或无效数据会抛出 IOException。 */
    public static StandardizationResult read_zip(Path path, String memberName) throws IOException {
        StandardizationResult result = readArchive(path, memberName, StandardizationResult.class);
        if (result.run_id == null || result.status == null || result.next_action == null
                || result.message == null || result.client == null || result.rule_snapshot == null
                || result.summary == null || result.file_results == null || result.stages == null
                || result.qc_client == null || result.business_summary == null
                || result.deliverable == null || result.dataset == null) {
            throw new IOException("完整结果缺少必要字段；请确认不是 dataset ZIP");
        }
        if (result.artifact_refs == null || result.artifact_refs.stream().anyMatch(java.util.Objects::isNull)) {
            throw new IOException("artifact_refs 必须是字符串数组");
        }
        if (result.file_results.stream().anyMatch(item -> item == null
                || item.file_id == null || item.file_name == null || item.status == null)) {
            throw new IOException("file_results 元素必须包含 file_id、file_name、status");
        }
        result.dataset.validate();
        return result;
    }

    /** 读取 Python write_dataset 生成的六张表；不包含运行状态等外层字段。 */
    public static StandardizationDataset read_dataset(Path path) throws IOException {
        return read_dataset(path, "dataset.json");
    }

    public static StandardizationDataset read_dataset(Path path, String memberName) throws IOException {
        StandardizationDataset dataset = readArchive(path, memberName, StandardizationDataset.class);
        dataset.validate();
        return dataset;
    }

    /** 对应 Python result.write_dataset：只写六张表，默认成员名 dataset.json。 */
    public Path write_dataset(Path path) throws IOException {
        return write_dataset(path, dataset, "dataset.json");
    }

    public Path write_dataset(Path path, String memberName) throws IOException {
        return write_dataset(path, dataset, memberName);
    }

    /** 已有独立 dataset 时，无需构造完整的 StandardizationResult。 */
    public static Path write_dataset(Path path, StandardizationDataset dataset) throws IOException {
        return write_dataset(path, dataset, "dataset.json");
    }

    /**
     * 直接将 JSON 编码到 ZIP 输出流，不构造完整 JSON 字符串或字节数组。
     * DTO 本身仍驻留内存。先写同目录临时文件，写入失败不覆盖原文件。
     */
    public static Path write_dataset(Path path, StandardizationDataset dataset, String memberName)
            throws IOException {
        validateMemberName(memberName);
        if (dataset == null) {
            throw new IOException("dataset 不能为空");
        }
        dataset.validate();
        Path destination = path.toAbsolutePath().normalize();
        Files.createDirectories(destination.getParent());
        Path temporary = Files.createTempFile(destination.getParent(), ".dataset-", ".tmp");
        try {
            try (ZipOutputStream zip = new ZipOutputStream(Files.newOutputStream(temporary))) {
                zip.putNextEntry(new ZipEntry(memberName));
                try (JsonGenerator json = MAPPER.getFactory().createGenerator(zip)) {
                    // JSON 编码器关闭时只刷新数据，由外层 ZIP 完成成员及目录写入。
                    json.disable(JsonGenerator.Feature.AUTO_CLOSE_TARGET);
                    MAPPER.writeValue(json, dataset);
                }
                zip.closeEntry();
            }
            try {
                Files.move(temporary, destination, StandardCopyOption.ATOMIC_MOVE,
                        StandardCopyOption.REPLACE_EXISTING);
            } catch (AtomicMoveNotSupportedException unsupported) {
                Files.move(temporary, destination, StandardCopyOption.REPLACE_EXISTING);
            }
            return destination;
        } finally {
            Files.deleteIfExists(temporary);
        }
    }

    private static void validateMemberName(String memberName) throws IOException {
        if (memberName == null || memberName.isBlank() || memberName.contains("/")
                || memberName.contains("\\") || memberName.equals(".") || memberName.equals("..")) {
            throw new IOException("member_name 必须是 ZIP 根目录下的单个文件名");
        }
    }

    private static <T> T readArchive(Path path, String memberName, Class<T> type) throws IOException {
        validateMemberName(memberName);
        try (ZipFile zip = new ZipFile(path.toFile())) {
            List<ZipEntry> matches = new ArrayList<>();
            zip.stream().filter(entry -> memberName.equals(entry.getName())).forEach(matches::add);
            if (matches.size() != 1 || matches.get(0).isDirectory()) {
                throw new IOException("ZIP 中必须存在且仅存在一个成员：" + memberName);
            }
            try (InputStream input = zip.getInputStream(matches.get(0))) {
                T result = MAPPER.readValue(input, type);
                if (result == null) {
                    throw new IOException("JSON 根节点必须是对象，不能为 null");
                }
                return result;
            }
        }
    }
}
