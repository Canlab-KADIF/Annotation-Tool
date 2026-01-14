package ai.basic.x1.usecase;

import ai.basic.x1.adapter.dto.AnnotationPathResponseDTO;
import ai.basic.x1.adapter.dto.RawDataPathDTO;
import ai.basic.x1.adapter.port.dao.*;
import ai.basic.x1.adapter.port.dao.mybatis.model.*;
import ai.basic.x1.entity.DataAnnotationObjectBO;
import ai.basic.x1.entity.ModelRunRecordBO;
import ai.basic.x1.usecase.exception.UsecaseCode;
import ai.basic.x1.usecase.exception.UsecaseException;
import ai.basic.x1.util.DefaultConverter;
import cn.hutool.core.collection.CollUtil;
import cn.hutool.core.date.DatePattern;
import cn.hutool.core.date.TemporalAccessorUtil;
import cn.hutool.core.io.FileUtil;
import cn.hutool.core.util.StrUtil;
import com.baomidou.mybatisplus.core.conditions.query.LambdaQueryWrapper;
import com.baomidou.mybatisplus.core.toolkit.Wrappers;
import lombok.extern.slf4j.Slf4j;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.beans.factory.annotation.Value;

import java.io.File;
import java.nio.charset.StandardCharsets;
import java.nio.file.Paths;
import java.time.OffsetDateTime;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.stream.Collectors;

/**
 * Use case for dataset download operations
 * Handles retrieval of raw data paths and export of annotation data
 */
@Slf4j
public class DatasetDownloadUseCase {

    @Autowired
    private DatasetDAO datasetDAO;

    @Autowired
    private UploadRecordDAO uploadRecordDAO;

    @Autowired
    private DataAnnotationObjectDAO dataAnnotationObjectDAO;

    @Autowired
    private ModelRunRecordDAO modelRunRecordDAO;

    @Autowired
    private DataAnnotationObjectUseCase dataAnnotationObjectUseCase;

    @Autowired
    private DataInfoDAO dataInfoDAO;

    @Value("${MOUNTED_DATA_PATH:/media/keti-hw/T9/gkes_merge/annotation_tool}")
    private String mountedDataPath;

    @Value("${file.tempPath:/tmp/xtreme1/}")
    private String tempPath;

    /**
     * Get the full filesystem path to the original uploaded zip file
     *
     * @param datasetName Dataset name
     * @return RawDataPathDTO containing the zip file path
     */
    public RawDataPathDTO getRawDataPath(String datasetName) {
        log.info("Getting raw data path for dataset: {}", datasetName);

        // Find dataset by name
        Dataset dataset = findDatasetByName(datasetName);
        
        // Query upload record to get filename directly
        var uploadRecordWrapper = Wrappers.lambdaQuery(UploadRecord.class)
                .eq(UploadRecord::getDatasetId, dataset.getId())
                .orderByDesc(UploadRecord::getCreatedAt)
                .last("LIMIT 1");
        
        UploadRecord uploadRecord = uploadRecordDAO.getOne(uploadRecordWrapper);
        if (uploadRecord == null || StrUtil.isBlank(uploadRecord.getFileName())) {
            throw new UsecaseException(UsecaseCode.NOT_FOUND, 
                    "No upload record found for dataset: " + datasetName);
        }

        // Construct local filesystem path directly
        // export_packages is on local filesystem, not in MinIO
        String fileName = uploadRecord.getFileName();
        String localPath = Paths.get(mountedDataPath, datasetName, "export_packages", fileName).toString();
        
        // Verify file exists
        if (!FileUtil.exist(localPath)) {
            log.warn("File does not exist at path: {}", localPath);
            throw new UsecaseException(UsecaseCode.NOT_FOUND, 
                    "Original zip file not found at: " + localPath);
        }

        log.info("Raw data path found: {}", localPath);
        return RawDataPathDTO.builder()
                .zipPath(localPath)
                .datasetName(datasetName)
                .build();
    }

    /**
     * Export annotation data for ROS and latest MODEL results
     *
     * @param datasetName Dataset name
     * @return AnnotationPathResponseDTO containing export path and status
     */
    public AnnotationPathResponseDTO getAnnotationPath(String datasetName) {
        log.info("Exporting annotation data for dataset: {}", datasetName);

        try {
            // Find dataset by name
            Dataset dataset = findDatasetByName(datasetName);
            Long datasetId = dataset.getId();

            // Collect source IDs to export: GT (-1), ROS (-99), and latest MODEL
            List<Long> sourceIds = new ArrayList<>();
            
            // Add GT (-1)
            long gtCount = dataAnnotationObjectDAO.countByDatasetIdAndSourceId(datasetId, -1L);
            if (gtCount > 0) {
                sourceIds.add(-1L);
                log.info("Found {} GT annotations", gtCount);
            }
            
            // Add ROS (-99)
            long rosCount = dataAnnotationObjectDAO.countByDatasetIdAndSourceId(datasetId, -99L);
            if (rosCount > 0) {
                sourceIds.add(-99L);
                log.info("Found {} ROS annotations", rosCount);
            }

            // Find latest successful model run
            var modelRunWrapper = Wrappers.lambdaQuery(ModelRunRecord.class)
                    .eq(ModelRunRecord::getDatasetId, datasetId)
                    .in(ModelRunRecord::getStatus, List.of(
                            ai.basic.x1.entity.enums.RunStatusEnum.SUCCESS,
                            ai.basic.x1.entity.enums.RunStatusEnum.SUCCESS_WITH_ERROR))
                    .orderByDesc(ModelRunRecord::getCreatedAt)
                    .last("LIMIT 1");
            
            ModelRunRecord latestModelRun = modelRunRecordDAO.getOne(modelRunWrapper);
            if (latestModelRun != null) {
                Long latestModelRunId = latestModelRun.getId();
                long modelCount = dataAnnotationObjectDAO.countByDatasetIdAndSourceId(datasetId, latestModelRunId);
                if (modelCount > 0) {
                    sourceIds.add(latestModelRunId);
                    log.info("Found {} MODEL annotations from latest run (runId: {})", modelCount, latestModelRunId);
                }
            }

            if (sourceIds.isEmpty()) {
                return AnnotationPathResponseDTO.builder()
                        .annotationPath(null)
                        .status("FAILED")
                        .message("No annotations found for GT, ROS, or MODEL")
                        .build();
            }

            // Create temp directory for annotation files
            String tempDir = tempPath + "results";
            FileUtil.mkdir(tempDir);

            try {
                // Query all annotations for these source IDs
                var annotationsWrapper = Wrappers.lambdaQuery(DataAnnotationObject.class)
                        .eq(DataAnnotationObject::getDatasetId, datasetId)
                        .in(DataAnnotationObject::getSourceId, sourceIds);
                
                var annotations = dataAnnotationObjectDAO.list(annotationsWrapper);
                log.info("Found {} total annotations to export", annotations.size());

                // Group by sourceId and dataId
                var annotationsBySource = annotations.stream()
                        .collect(Collectors.groupingBy(
                                DataAnnotationObject::getSourceId,
                                Collectors.groupingBy(DataAnnotationObject::getDataId)
                        ));

                // Map source IDs to folder names
                Map<Long, String> sourceFolderMap = new java.util.HashMap<>();
                sourceFolderMap.put(-1L, "GT");
                sourceFolderMap.put(-99L, "ROS");
                if (latestModelRun != null) {
                    sourceFolderMap.put(latestModelRun.getId(), "MODEL");
                }

                var jsonConfig = cn.hutool.json.JSONConfig.create().setIgnoreNullValue(false);

                // Write annotation JSON files organized by source
                annotationsBySource.forEach((sourceId, dataAnnotations) -> {
                    String sourceName = sourceFolderMap.getOrDefault(sourceId, "UNKNOWN_" + sourceId);
                    
                    dataAnnotations.forEach((dataId, dataAnnotationList) -> {
                        // Get data name from first annotation
                        if (!dataAnnotationList.isEmpty()) {
                            // Convert annotations to BOs
                            var objects = dataAnnotationList.stream()
                                    .map(anno -> DefaultConverter.convert(anno, ai.basic.x1.entity.DataAnnotationObjectBO.class))
                                    .collect(Collectors.toList());
                            
                            // Get data file name - we need to query dataInfo
                            var dataInfo = dataInfoDAO.getById(dataId);
                            if (dataInfo != null) {
                                String fileName = dataInfo.getName();
                                String filePath = String.format("%s/%s/%s.json", tempDir, sourceName, fileName);
                                
                                // Create JSON content
                                cn.hutool.json.JSON json = cn.hutool.json.JSONUtil.parse(objects, jsonConfig);
                                File file = new File(filePath);
                                FileUtil.mkdir(file.getParentFile());
                                FileUtil.writeString(cn.hutool.json.JSONUtil.toJsonPrettyStr(json), filePath, StandardCharsets.UTF_8);
                                log.info("Written annotation file: {}", filePath);
                            }
                        }
                    });
                });

                // Create tar archive
                String outputPath = Paths.get(mountedDataPath, datasetName, "export_packages/annotations.tar").toString();
                
                try {
                    File tarFile = ai.basic.x1.util.TarUtil.tar(new File(tempDir), new File(outputPath));
                    log.info("Created tar archive at: {}", outputPath);
                    
                    // Verify the tar file was actually created
                    if (!FileUtil.exist(outputPath)) {
                        log.error("Tar archive was not created at: {}", outputPath);
                        return AnnotationPathResponseDTO.builder()
                                .annotationPath(null)
                                .status("FAILED")
                                .message("Failed to create tar archive - file does not exist")
                                .build();
                    }
                    
                    long fileSize = FileUtil.size(new File(outputPath));
                    log.info("Tar archive verified, size: {} bytes", fileSize);

                    return AnnotationPathResponseDTO.builder()
                            .annotationPath(outputPath)
                            .status("SUCCESS")
                            .message(String.format("Exported %d annotations from %d source(s), archive size: %d bytes", 
                                    annotations.size(), sourceIds.size(), fileSize))
                            .build();
                            
                } catch (Exception tarException) {
                    log.error("Failed to create tar archive", tarException);
                    return AnnotationPathResponseDTO.builder()
                            .annotationPath(null)
                            .status("FAILED")
                            .message("Tar creation failed: " + tarException.getMessage())
                            .build();
                }

            } finally {
                // Clean up temp directory
                FileUtil.del(tempDir);
            }

        } catch (UsecaseException e) {
            throw e;
        } catch (Exception e) {
            log.error("Failed to export annotation data for dataset: {}", datasetName, e);
            return AnnotationPathResponseDTO.builder()
                    .annotationPath(null)
                    .status("FAILED")
                    .message("Export failed: " + e.getMessage())
                    .build();
        }
    }

    /**
     * Get raw zip file path for a dataset
     *
     * @param datasetName Dataset name
     * @return Path to raw zip file, or null if not found
     */
    private String getRawZipPath(String datasetName) {
        try {
            Dataset dataset = findDatasetByName(datasetName);
            var uploadRecordWrapper = Wrappers.lambdaQuery(UploadRecord.class)
                    .eq(UploadRecord::getDatasetId, dataset.getId())
                    .orderByDesc(UploadRecord::getCreatedAt)
                    .last("LIMIT 1");
            
            UploadRecord uploadRecord = uploadRecordDAO.getOne(uploadRecordWrapper);
            if (uploadRecord != null && StrUtil.isNotBlank(uploadRecord.getFileName())) {
                String fileName = uploadRecord.getFileName();
                return Paths.get(mountedDataPath, datasetName, "export_packages", fileName).toString();
            }
        } catch (Exception e) {
            log.warn("Could not get raw zip path for dataset: {}", datasetName, e);
        }
        return null;
    }

    /**
     * Find dataset by name
     *
     * @param datasetName Dataset name
     * @return Dataset entity
     * @throws UsecaseException if dataset not found
     */
    private Dataset findDatasetByName(String datasetName) {
        var datasetWrapper = Wrappers.lambdaQuery(Dataset.class)
                .eq(Dataset::getName, datasetName)
                .eq(Dataset::getIsDeleted, false);
        
        Dataset dataset = datasetDAO.getOne(datasetWrapper);
        if (dataset == null) {
            throw new UsecaseException(UsecaseCode.DATASET_NOT_FOUND, 
                    "Dataset not found: " + datasetName);
        }
        return dataset;
    }
}
