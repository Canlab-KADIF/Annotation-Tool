package ai.basic.x1.adapter.dto;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

import javax.validation.constraints.NotBlank;

/**
 * Request DTO for annotation path endpoint
 */
@Data
@NoArgsConstructor
@AllArgsConstructor
public class AnnotationPathRequestDTO {
    
    /**
     * Dataset name
     */
    @NotBlank(message = "Dataset name cannot be blank")
    private String datasetName;
}
