package ai.basic.x1.adapter.api.controller;

import ai.basic.x1.adapter.dto.AnnotationPathRequestDTO;
import ai.basic.x1.adapter.dto.AnnotationPathResponseDTO;
import ai.basic.x1.adapter.dto.RawDataPathDTO;
import ai.basic.x1.usecase.DatasetDownloadUseCase;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.validation.annotation.Validated;
import org.springframework.web.bind.annotation.*;

import javax.validation.constraints.NotBlank;

/**
 * Controller for dataset download operations
 * Handles raw data path retrieval and annotation export
 */
@RestController
@RequestMapping("/dataset")
@Validated
public class DatasetDownloadController {

    @Autowired
    private DatasetDownloadUseCase datasetDownloadUseCase;

    /**
     * Get the full filesystem path to the original uploaded zip file
     *
     * @param datasetName Dataset name
     * @return RawDataPathDTO containing the zip file path
     */
    @GetMapping("/getRawDataPath")
    public RawDataPathDTO getRawDataPath(
            @NotBlank(message = "datasetName cannot be blank")
            @RequestParam String datasetName) {
        return datasetDownloadUseCase.getRawDataPath(datasetName);
    }

    /**
     * Export annotation data for ROS and latest MODEL results
     *
     * @param requestDTO Request containing dataset name
     * @return AnnotationPathResponseDTO containing export path and status
     */
    @PostMapping("/getAnnotationPath")
    public AnnotationPathResponseDTO getAnnotationPath(
            @RequestBody @Validated AnnotationPathRequestDTO requestDTO) {
        return datasetDownloadUseCase.getAnnotationPath(requestDTO.getDatasetName());
    }
}
