package ai.basic.x1.adapter.dto;

import lombok.AllArgsConstructor;
import lombok.Builder;
import lombok.Data;
import lombok.NoArgsConstructor;

/**
 * Response DTO for annotation path endpoint
 */
@Data
@Builder
@NoArgsConstructor
@AllArgsConstructor
public class AnnotationPathResponseDTO {
    
    /**
     * Full path to exported annotation tar file
     */
    private String annotationPath;
    
    /**
     * Export status: SUCCESS, FAILED, IN_PROGRESS
     */
    private String status;
    
    /**
     * Error message if failed
     */
    private String message;
}
